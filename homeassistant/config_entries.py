"""Manage config entries in Home Assistant."""

import asyncio
from collections import UserDict, defaultdict
from collections.abc import (
    Callable,
    Coroutine,
    Generator,
    Hashable,
    Iterable,
    Mapping,
    ValuesView,
)
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum
import functools
from functools import cache
import logging
from random import randint
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    NamedTuple,
    Protocol,
    Self,
    TypedDict,
    cast,
    override,
)

from async_interrupt import interrupt
import orjson
import probatio
from propcache.api import cached_property

from . import data_entry_flow, loader
from .const import (
    CONF_NAME,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from .core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    Event,
    HassJob,
    HassJobType,
    HomeAssistant,
    callback,
    verify_event_loop_thread,
)
from .data_entry_flow import FLOW_NOT_COMPLETE_STEPS, FlowContext, FlowResult
from .exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from .helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    restore_state,
    storage,
)
from .helpers.debounce import Debouncer
from .helpers.deprecation import (
    DeprecatedConstant,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from .helpers.discovery_flow import DiscoveryKey
from .helpers.dispatcher import SignalType, async_dispatcher_send_internal
from .helpers.event import (
    RANDOM_MICROSECOND_MAX,
    RANDOM_MICROSECOND_MIN,
    async_call_later,
)
from .helpers.frame import ReportBehavior, report_usage
from .helpers.json import (
    cached_json_fragment,
    cached_json_fragment_sorted,
    find_paths_unserializable_data,
    json_dumps_sorted,
    json_encoder_default,
    json_fragment,
    save_json,
)
from .helpers.start import async_at_started
from .helpers.typing import ConfigType, DiscoveryInfoType, NoEventData, Undefined
from .loader import async_suggest_report_issue
from .setup import (
    SetupPhases,
    async_pause_setup,
    async_process_deps_reqs,
    async_setup_component,
    async_start_setup,
    async_wait_component,
)
from .util import ulid as ulid_util
from .util.async_ import create_eager_task
from .util.decorator import Registry
from .util.dt import utc_from_timestamp, utcnow
from .util.enum import try_parse_enum
from .util.file import write_utf8_file_atomic

if TYPE_CHECKING:
    from .components.bluetooth import BluetoothServiceInfoBleak
    from .helpers.service_info.dhcp import DhcpServiceInfo
    from .helpers.service_info.hassio import HassioServiceInfo
    from .helpers.service_info.mqtt import MqttServiceInfo
    from .helpers.service_info.ssdp import SsdpServiceInfo
    from .helpers.service_info.usb import UsbServiceInfo
    from .helpers.service_info.zeroconf import ZeroconfServiceInfo


_LOGGER = logging.getLogger(__name__)

SOURCE_BLUETOOTH = "bluetooth"
SOURCE_DHCP = "dhcp"
SOURCE_DISCOVERY = "discovery"
SOURCE_ESPHOME = "esphome"
SOURCE_HARDWARE = "hardware"
SOURCE_HASSIO = "hassio"
SOURCE_HOMEKIT = "homekit"
SOURCE_IMPORT = "import"
SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
SOURCE_MQTT = "mqtt"
SOURCE_SSDP = "ssdp"
SOURCE_SYSTEM = "system"
SOURCE_USB = "usb"
SOURCE_USER = "user"
SOURCE_ZEROCONF = "zeroconf"

# If a user wants to hide a discovery from the UI they can "Ignore" it. The
# config_entries/ignore_flow websocket command creates a config entry with this
# source and while it exists normal discoveries with the same unique id are ignored.
SOURCE_IGNORE = "ignore"

# This is used to signal that re-authentication is required by the user.
SOURCE_REAUTH = "reauth"

# This is used to initiate a reconfigure flow by the user.
SOURCE_RECONFIGURE = "reconfigure"

HANDLERS: Registry[str, type[ConfigFlow]] = Registry()

STORAGE_KEY = "core.config_entries"
STORAGE_VERSION = 1
STORAGE_VERSION_MINOR = 5

SAVE_DELAY = 1

DISCOVERY_COOLDOWN = 1

SETUP_RETRY_MAX_WAIT = 600  # 10 minutes
SETUP_RETRY_AFTER_MAX_WAIT = 86400  # 1 day

ISSUE_UNIQUE_ID_COLLISION = "config_entry_unique_id_collision"
ISSUE_UNIQUE_ID_COLLISIONS_REMOVED = "config_entry_unique_id_collisions_removed"
ISSUE_UNSERIALIZABLE_ENTRIES_REMOVED = "config_entry_unserializable_removed"
UNIQUE_ID_COLLISION_TITLE_LIMIT = 5


class ConfigEntryState(Enum):
    """Config entry state."""

    LOADED = "loaded", True
    """The config entry has been set up successfully"""
    SETUP_ERROR = "setup_error", True
    """There was an error while trying to set up this config entry"""
    MIGRATION_ERROR = "migration_error", False
    """There was an error while trying to migrate the config entry to a new version"""
    SETUP_RETRY = "setup_retry", True
    """The config entry was not ready to be set up yet, but might be later"""
    NOT_LOADED = "not_loaded", True
    """The config entry has not been loaded"""
    FAILED_UNLOAD = "failed_unload", False
    """An error occurred when trying to unload the entry"""
    SETUP_IN_PROGRESS = "setup_in_progress", False
    """The config entry is setting up."""
    UNLOAD_IN_PROGRESS = "unload_in_progress", False
    """The config entry is being unloaded."""

    _recoverable: bool

    def __new__(cls, value: str, recoverable: bool) -> Self:
        """Create new ConfigEntryState."""
        obj = object.__new__(cls)
        obj._value_ = value
        obj._recoverable = recoverable
        return obj

    @property
    def recoverable(self) -> bool:
        """Get if the state is recoverable.

        If the entry state is recoverable, unloads
        and reloads are allowed.
        """
        return self._recoverable


DEFAULT_DISCOVERY_UNIQUE_ID = "default_discovery_unique_id"
DISCOVERY_SOURCES = {
    SOURCE_BLUETOOTH,
    SOURCE_DHCP,
    SOURCE_DISCOVERY,
    SOURCE_HARDWARE,
    SOURCE_HASSIO,
    SOURCE_HOMEKIT,
    SOURCE_IMPORT,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_MQTT,
    SOURCE_SSDP,
    SOURCE_SYSTEM,
    SOURCE_USB,
    SOURCE_ZEROCONF,
}

EVENT_FLOW_DISCOVERED = "config_entry_discovered"

SIGNAL_CONFIG_ENTRY_CHANGED = SignalType["ConfigEntryChange", "ConfigEntry"](
    "config_entry_changed"
)


@cache
def signal_discovered_config_entry_removed(
    discovery_domain: str,
) -> SignalType[ConfigEntry]:
    """Format signal."""
    return SignalType(f"{discovery_domain}_discovered_config_entry_removed")


NO_RESET_TRIES_STATES = {
    ConfigEntryState.SETUP_RETRY,
    ConfigEntryState.SETUP_IN_PROGRESS,
}


class ConfigEntryChange(StrEnum):
    """What was changed in a config entry."""

    ADDED = "added"
    REMOVED = "removed"
    UPDATED = "updated"


class ConfigEntryDisabler(StrEnum):
    """What disabled a config entry."""

    USER = "user"


RELOAD_AFTER_UPDATE_DELAY = 30

# Connection classes aren't used anymore since 2021.6.0
_DEPRECATED_CONN_CLASS_CLOUD_PUSH = DeprecatedConstant("cloud_push", None, "2027.5.0")
_DEPRECATED_CONN_CLASS_CLOUD_POLL = DeprecatedConstant("cloud_poll", None, "2027.5.0")
_DEPRECATED_CONN_CLASS_LOCAL_PUSH = DeprecatedConstant("local_push", None, "2027.5.0")
_DEPRECATED_CONN_CLASS_LOCAL_POLL = DeprecatedConstant("local_poll", None, "2027.5.0")
_DEPRECATED_CONN_CLASS_ASSUMED = DeprecatedConstant("assumed", None, "2027.5.0")
_DEPRECATED_CONN_CLASS_UNKNOWN = DeprecatedConstant("unknown", None, "2027.5.0")


class ConfigError(HomeAssistantError):
    """Error while configuring an account."""


class UnknownEntry(ConfigError):
    """Unknown entry specified."""


class UnknownSubEntry(ConfigError):
    """Unknown subentry specified."""


class OperationNotAllowed(ConfigError):
    """Raised when a config entry operation is not allowed."""


type UpdateListenerType = Callable[
    [HomeAssistant, ConfigEntry], Coroutine[Any, Any, None]
]

STATE_KEYS = {
    "state",
    "reason",
    "error_reason_translation_domain",
    "error_reason_translation_key",
    "error_reason_translation_placeholders",
}
FROZEN_CONFIG_ENTRY_ATTRS = {"entry_id", "domain", "sandbox", *STATE_KEYS}
UPDATE_ENTRY_CONFIG_ENTRY_ATTRS = {
    "unique_id",
    "title",
    "data",
    "options",
    "pref_disable_new_entities",
    "pref_disable_polling",
    "minor_version",
    "version",
}


class _SetupErrorReason(NamedTuple):
    """Error details from a failed config entry setup or migration.

    Field order matches the arguments of `_async_set_state` after `state`,
    so an instance can be unpacked directly into it. All fields `None` means
    no additional error information is available.
    """

    reason: str | None = None
    translation_key: str | None = None
    translation_placeholders: dict[str, str] | None = None
    translation_domain: str | None = None


class ConfigFlowContext(FlowContext, total=False):
    """Typed context dict for config flow."""

    alternative_domain: str
    configuration_url: str
    discovery_key: DiscoveryKey
    dismiss_protected: bool
    entry_id: str
    title_placeholders: Mapping[str, str]
    unique_id: str | None


class ConfigFlowResult(FlowResult[ConfigFlowContext, str], total=False):
    """Typed result dict for config flow."""

    # Extra keys, only present if type is CREATE_ENTRY
    next_flow: tuple[FlowType, str]  # (flow type, flow id)
    minor_version: int
    options: Mapping[str, Any]
    result: ConfigEntry
    sandbox: str
    subentries: Iterable[ConfigSubentryData]
    version: int


class FlowType(StrEnum):
    """Flow type supported in `next_flow` of ConfigFlowResult."""

    CONFIG_FLOW = "config_flow"
    OPTIONS_FLOW = "options_flow"
    CONFIG_SUBENTRIES_FLOW = "config_subentries_flow"


def _validate_item(*, disabled_by: ConfigEntryDisabler | Any | None = None) -> None:
    """Validate config entry item."""

    if disabled_by is not None and not isinstance(disabled_by, ConfigEntryDisabler):
        raise TypeError(
            f"disabled_by must be a ConfigEntryDisabler value, got {disabled_by}"
        )


def _async_process_entry_method_result(
    domain: str, method: str, result: bool | None
) -> None:
    """Raise if the return value of a config entry method means it failed.

    Only custom integrations may still return a boolean. False and any other
    value than a boolean or None are converted to a `ConfigEntryError`.
    See https://github.com/home-assistant/architecture/discussions/1463
    """
    if result is None:
        return
    if isinstance(result, bool):
        report_usage(
            f"returns a boolean from {method}, which should return None",
            core_integration_behavior=ReportBehavior.ERROR,
            custom_integration_behavior=ReportBehavior.IGNORE,
            integration_domain=domain,
        )
        if result:
            return
    else:
        _LOGGER.error(  # type: ignore[unreachable]
            "%s.%s returned %r, which is not supported", domain, method, result
        )
    raise ConfigEntryError(
        translation_domain=HOMEASSISTANT_DOMAIN,
        translation_key=f"{method}_failed",
    )


class ConfigSubentryData(TypedDict):
    """Container for configuration subentry data.

    Returned by integrations, a subentry_id will be assigned automatically.
    """

    data: Mapping[str, Any]
    subentry_type: str
    title: str
    unique_id: str | None


class ConfigSubentryDataWithId(ConfigSubentryData):
    """Container for configuration subentry data.

    This type is used when loading existing subentries from storage.
    """

    subentry_id: str


class SubentryFlowContext(FlowContext, total=False):
    """Typed context dict for subentry flow."""

    entry_id: str
    subentry_id: str


class SubentryFlowResult(FlowResult[SubentryFlowContext, tuple[str, str]], total=False):
    """Typed result dict for subentry flow."""

    unique_id: str | None


@dataclass(frozen=True, kw_only=True)
class ConfigSubentry:
    """Container for a configuration subentry."""

    data: MappingProxyType[str, Any]
    subentry_id: str = field(default_factory=ulid_util.ulid_now)
    subentry_type: str
    title: str
    unique_id: str | None

    def as_dict(self) -> ConfigSubentryDataWithId:
        """Return dictionary version of this subentry."""
        return {
            "data": dict(self.data),
            "subentry_id": self.subentry_id,
            "subentry_type": self.subentry_type,
            "title": self.title,
            "unique_id": self.unique_id,
        }


class ConfigEntry[_DataT = Any]:
    """Hold a configuration entry."""

    entry_id: str
    domain: str
    title: str
    data: MappingProxyType[str, Any]
    runtime_data: _DataT
    options: MappingProxyType[str, Any]
    subentries: MappingProxyType[str, ConfigSubentry]
    unique_id: str | None
    state: ConfigEntryState
    reason: str | None
    error_reason_translation_domain: str | None
    error_reason_translation_key: str | None
    error_reason_translation_placeholders: dict[str, Any] | None
    pref_disable_new_entities: bool
    pref_disable_polling: bool
    version: int
    source: str
    minor_version: int
    disabled_by: ConfigEntryDisabler | None
    supports_unload: bool | None
    supports_remove_device: bool | None
    _supports_options: bool | None
    _supports_reconfigure: bool | None
    _supported_subentry_types: dict[str, dict[str, bool]] | None
    update_listeners: list[UpdateListenerType]
    _async_cancel_retry_setup: Callable[[], Any] | None
    _on_unload: list[Callable[[], Coroutine[Any, Any, None] | None]] | None
    _on_state_change: list[CALLBACK_TYPE] | None
    setup_lock: asyncio.Lock
    _reauth_lock: asyncio.Lock
    _tasks: set[asyncio.Future[Any]]
    _background_tasks: set[asyncio.Future[Any]]
    _integration_for_domain: loader.Integration | None
    _tries: int
    _setup_retry_after: float | None
    _migration_pending: bool
    _migrated: bool
    created_at: datetime
    modified_at: datetime
    discovery_keys: MappingProxyType[str, tuple[DiscoveryKey, ...]]
    sandbox: str | None

    def __init__(
        self,
        *,
        created_at: datetime | None = None,
        data: Mapping[str, Any],
        disabled_by: ConfigEntryDisabler | None = None,
        discovery_keys: MappingProxyType[str, tuple[DiscoveryKey, ...]],
        domain: str,
        entry_id: str | None = None,
        minor_version: int,
        modified_at: datetime | None = None,
        options: Mapping[str, Any] | None,
        pref_disable_new_entities: bool | None = None,
        pref_disable_polling: bool | None = None,
        sandbox: str | None = None,
        source: str,
        state: ConfigEntryState = ConfigEntryState.NOT_LOADED,
        subentries_data: Iterable[ConfigSubentryData | ConfigSubentryDataWithId] | None,
        title: str,
        unique_id: str | None,
        version: int,
    ) -> None:
        """Initialize a config entry."""
        _setter = object.__setattr__
        # Unique id of the config entry
        _setter(self, "entry_id", entry_id or ulid_util.ulid_now())

        # Version of the configuration.
        _setter(self, "version", version)
        _setter(self, "minor_version", minor_version)

        # Domain the configuration belongs to
        _setter(self, "domain", domain)

        # Title of the configuration
        _setter(self, "title", title)

        # Config data
        _setter(self, "data", MappingProxyType(data))

        # Entry options
        _setter(self, "options", MappingProxyType(options or {}))

        # Subentries
        subentries_data = subentries_data or ()
        subentries = {}
        for subentry_data in subentries_data:
            subentry_kwargs = {}
            if "subentry_id" in subentry_data:
                # If subentry_data has key "subentry_id", we're loading from storage
                subentry_kwargs["subentry_id"] = subentry_data["subentry_id"]  # type: ignore[typeddict-item]
            subentry = ConfigSubentry(
                data=MappingProxyType(subentry_data["data"]),
                subentry_type=subentry_data["subentry_type"],
                title=subentry_data["title"],
                unique_id=subentry_data.get("unique_id"),
                **subentry_kwargs,
            )
            subentries[subentry.subentry_id] = subentry

        _setter(self, "subentries", MappingProxyType(subentries))

        # Entry system options
        if pref_disable_new_entities is None:
            pref_disable_new_entities = False

        _setter(self, "pref_disable_new_entities", pref_disable_new_entities)

        if pref_disable_polling is None:
            pref_disable_polling = False

        _setter(self, "pref_disable_polling", pref_disable_polling)

        # Source of the configuration (user, discovery, cloud)
        _setter(self, "source", source)

        # State of the entry (LOADED, NOT_LOADED)
        _setter(self, "state", state)

        # Unique ID of this entry.
        _setter(self, "unique_id", unique_id)

        # Config entry is disabled
        _validate_item(disabled_by=disabled_by)
        _setter(self, "disabled_by", disabled_by)

        # Supports unload
        _setter(self, "supports_unload", None)

        # Supports remove device
        _setter(self, "supports_remove_device", None)

        # Supports options
        _setter(self, "_supports_options", None)

        # Supports reconfigure
        _setter(self, "_supports_reconfigure", None)

        # Supports subentries
        _setter(self, "_supported_subentry_types", None)

        # Listeners to call on update
        _setter(self, "update_listeners", [])

        # Reason why config entry is in a failed state
        _setter(self, "reason", None)
        _setter(self, "error_reason_translation_domain", None)
        _setter(self, "error_reason_translation_key", None)
        _setter(self, "error_reason_translation_placeholders", None)

        # Function to cancel a scheduled retry
        _setter(self, "_async_cancel_retry_setup", None)

        # Hold list for actions to call on unload.
        _setter(self, "_on_unload", None)

        # Hold list for actions to call on state change.
        _setter(self, "_on_state_change", None)

        # Reload lock to prevent conflicting reloads
        _setter(self, "setup_lock", asyncio.Lock())
        # Reauth lock to prevent concurrent reauth flows
        _setter(self, "_reauth_lock", asyncio.Lock())

        _setter(self, "_tasks", set())
        _setter(self, "_background_tasks", set())

        _setter(self, "_integration_for_domain", None)
        _setter(self, "_tries", 0)
        _setter(self, "_migration_pending", False)
        _setter(self, "_migrated", False)

        # Delay requested by the last ConfigEntryNotReady, read by sandbox workers
        _setter(self, "_setup_retry_after", None)

        _setter(self, "created_at", created_at or utcnow())
        _setter(self, "modified_at", modified_at or utcnow())
        _setter(self, "discovery_keys", discovery_keys)

        # Placement is set before setup and persists with the config entry.
        _setter(self, "sandbox", sandbox)

    @override
    def __repr__(self) -> str:
        """Representation of ConfigEntry."""
        return (
            f"<ConfigEntry entry_id={self.entry_id}"
            f" version={self.version}"
            f" domain={self.domain}"
            f" title={self.title}"
            f" state={self.state}"
            f" unique_id={self.unique_id}>"
        )

    @override
    def __setattr__(self, key: str, value: Any) -> None:
        """Set an attribute."""
        if key in UPDATE_ENTRY_CONFIG_ENTRY_ATTRS:
            raise AttributeError(
                f"{key} cannot be changed directly, use async_update_entry instead"
            )
        if key in FROZEN_CONFIG_ENTRY_ATTRS:
            raise AttributeError(f"{key} cannot be changed")

        super().__setattr__(key, value)
        self.clear_state_cache()
        self.clear_storage_cache()

    @property
    def logger(self) -> logging.Logger:
        """Return logger for this config entry."""
        if self._integration_for_domain:
            return self._integration_for_domain.logger
        return _LOGGER

    @property
    def supports_options(self) -> bool:
        """Return if entry supports config options."""
        if self._supports_options is None and (handler := HANDLERS.get(self.domain)):
            # work out if handler has support for options flow
            object.__setattr__(
                self, "_supports_options", handler.async_supports_options_flow(self)
            )
        return self._supports_options or False

    @property
    def supports_reconfigure(self) -> bool:
        """Return if entry supports reconfigure step."""
        if self._supports_reconfigure is None and (
            handler := HANDLERS.get(self.domain)
        ):
            # work out if handler has support for reconfigure step
            object.__setattr__(
                self,
                "_supports_reconfigure",
                hasattr(handler, "async_step_reconfigure"),
            )
        return self._supports_reconfigure or False

    @property
    def supported_subentry_types(self) -> dict[str, dict[str, bool]]:
        """Return supported subentry types."""
        if self._supported_subentry_types is None and (
            handler := HANDLERS.get(self.domain)
        ):
            # work out sub entries supported by the handler
            supported_flows = handler.async_get_supported_subentry_types(self)
            object.__setattr__(
                self,
                "_supported_subentry_types",
                {
                    subentry_flow_type: {
                        "supports_reconfigure": hasattr(
                            subentry_flow_handler, "async_step_reconfigure"
                        )
                    }
                    for subentry_flow_type, subentry_flow_handler in (
                        supported_flows.items()
                    )
                },
            )
        return self._supported_subentry_types or {}

    def get_subentries_of_type(self, subentry_type: str) -> list[ConfigSubentry]:
        """Return subentries of a specified subentry type."""
        return [
            subentry
            for subentry in self.subentries.values()
            if subentry.subentry_type == subentry_type
        ]

    def clear_state_cache(self) -> None:
        """Clear cached properties that are included in as_json_fragment."""
        self.__dict__.pop("as_json_fragment", None)

    @cached_property
    def as_json_fragment(self) -> json_fragment:
        """Return JSON fragment of a config entry that is used for the API."""
        json_repr = {
            "created_at": self.created_at.timestamp(),
            "entry_id": self.entry_id,
            "domain": self.domain,
            "modified_at": self.modified_at.timestamp(),
            "title": self.title,
            "source": self.source,
            "state": self.state.value,
            "supports_options": self.supports_options,
            "supports_remove_device": self.supports_remove_device or False,
            "supports_unload": self.supports_unload or False,
            "supports_reconfigure": self.supports_reconfigure,
            "supported_subentry_types": self.supported_subentry_types,
            "pref_disable_new_entities": self.pref_disable_new_entities,
            "pref_disable_polling": self.pref_disable_polling,
            "disabled_by": self.disabled_by,
            "reason": self.reason,
            "error_reason_translation_domain": self.error_reason_translation_domain,
            "error_reason_translation_key": self.error_reason_translation_key,
            "error_reason_translation_placeholders": (
                self.error_reason_translation_placeholders
            ),
            "num_subentries": len(self.subentries),
        }
        return cached_json_fragment(json_repr)

    def clear_storage_cache(self) -> None:
        """Clear cached properties that are included in as_storage_fragment."""
        self.__dict__.pop("as_storage_fragment", None)

    @cached_property
    def as_storage_fragment(self) -> json_fragment:
        """Return a storage fragment for this entry."""
        return cached_json_fragment_sorted(self.as_dict())

    async def async_setup(
        self,
        hass: HomeAssistant,
        *,
        integration: loader.Integration | None = None,
    ) -> None:
        """Set up an entry."""
        if self.source == SOURCE_IGNORE or self.disabled_by:
            return

        # Route every setup path, including startup and retries, before local execution.
        if (router := hass.config_entries.router) is not None:
            try:
                result = await router.async_setup_entry(self)
            except (ConfigEntryError, ConfigEntryNotReady) as err:
                reason, retry_later = self.__async_handle_config_entry_setup_error(
                    hass, self.domain, err
                )
                if not retry_later:
                    self._async_set_state(hass, ConfigEntryState.SETUP_ERROR, *reason)
                return
            if result is not None:
                if result:
                    self._async_set_state(hass, ConfigEntryState.LOADED, None)
                return

        if self.sandbox is not None:
            # The entry's stored data is in the sandbox, so running it here would
            # start without that data.
            self._async_set_state(
                hass,
                ConfigEntryState.SETUP_ERROR,
                f"This entry belongs to the sandbox, but {self.domain} does not run"
                " there anymore. Add it to the sandbox integrations in"
                " configuration.yaml, or delete this entry and add it again",
            )
            return

        current_entry.set(self)
        try:
            await self.__async_setup_with_context(hass, integration)
        finally:
            current_entry.set(None)

    @callback
    def __async_handle_config_entry_setup_error(
        self,
        hass: HomeAssistant,
        integration_domain: str,
        exc: BaseException,
    ) -> tuple[_SetupErrorReason, bool]:
        """Log a config entry setup or migration error and extract its reason.

        For `ConfigEntryNotReady` the state is set to `SETUP_RETRY` and a retry
        is scheduled. An actual cancellation is re-raised.

        Returns:
            tuple[_SetupErrorReason, bool]:
                The error reason and whether a retry was scheduled, in which case
                the caller must return without setting a state.
        """
        logger = self.logger

        reason = _SetupErrorReason()
        retry_later = False

        if isinstance(exc, ConfigEntryError):
            reason = _SetupErrorReason(
                reason=str(exc) or "Unknown fatal config entry error",
                translation_key=exc.translation_key,
                translation_placeholders=exc.translation_placeholders,
                translation_domain=exc.translation_domain,
            )
            logger.exception(
                "Error migrating entry %s for %s: %s"
                if self._migration_pending
                else "Error setting up entry %s for %s: %s",
                self.title,
                self.domain,
                reason.reason,
            )

        elif isinstance(exc, ConfigEntryAuthFailed):
            message = str(exc)
            auth_base_message = "could not authenticate"
            auth_message = (
                f"{auth_base_message}: {message}" if message else auth_base_message
            )
            reason = _SetupErrorReason(
                reason=message or auth_base_message,
                translation_key=exc.translation_key,
                translation_placeholders=exc.translation_placeholders,
                translation_domain=exc.translation_domain,
            )
            logger.warning(
                "Config entry '%s' for %s integration %s",
                self.title,
                self.domain,
                auth_message,
            )
            logger.debug("Full exception", exc_info=True)  # noqa: LOG014
            self.async_start_reauth_if_available(hass)

        elif isinstance(exc, ConfigEntryNotReady):
            reason = _SetupErrorReason(
                reason=str(exc),
                translation_key=exc.translation_key,
                translation_placeholders=exc.translation_placeholders,
                translation_domain=exc.translation_domain,
            )
            retry_later = True
            self._setup_retry_after = exc.retry_after
            self._async_set_state(
                hass,
                ConfigEntryState.SETUP_RETRY,
                reason.reason or None,
                reason.translation_key,
                reason.translation_placeholders,
                reason.translation_domain,
            )
            wait_time = min(2**self._tries * 5, SETUP_RETRY_MAX_WAIT)
            if exc.retry_after is not None:
                # The backoff stays the floor, so a delay that has already
                # passed does not retry immediately.
                wait_time = max(
                    wait_time, min(exc.retry_after, SETUP_RETRY_AFTER_MAX_WAIT)
                )
            wait_time += (
                randint(RANDOM_MICROSECOND_MIN, RANDOM_MICROSECOND_MAX) / 1000000
            )
            self._tries += 1
            ready_message = (
                f"ready yet: {msg}" if (msg := reason.reason) else "ready yet"
            )
            logger.info(
                "Config entry migration '%s' for %s integration not %s; Retrying in %d seconds"
                if self._migration_pending
                else "Config entry '%s' for %s integration not %s; Retrying in %d seconds",
                self.title,
                self.domain,
                ready_message,
                wait_time,
            )
            logger.debug("Full exception", exc_info=True)  # noqa: LOG014

            if hass.state is CoreState.running:
                self._async_cancel_retry_setup = async_call_later(
                    hass,
                    wait_time,
                    HassJob(
                        functools.partial(self._async_setup_again, hass),
                        job_type=HassJobType.Callback,
                        cancel_on_shutdown=True,
                    ),
                )
            else:
                self._async_cancel_retry_setup = hass.bus.async_listen(
                    EVENT_HOMEASSISTANT_STARTED,
                    functools.partial(self._async_setup_again, hass),
                )

        elif isinstance(exc, asyncio.CancelledError):
            # We want to propagate CancelledError if we are being cancelled.
            if (task := asyncio.current_task()) and task.cancelling() > 0:
                logger.exception(
                    "Migration of config entry '%s' for %s integration cancelled"
                    if self._migration_pending
                    else "Setup of config entry '%s' for %s integration cancelled",
                    self.title,
                    self.domain,
                )
                self._async_set_state(
                    hass,
                    ConfigEntryState.SETUP_ERROR,
                    None,
                    None,
                    None,
                    None,
                )
                raise exc

            # This was not a "real" cancellation, log it and treat as a normal error.
            logger.exception(
                "Error migrating entry %s for %s"
                if self._migration_pending
                else "Error setting up entry %s for %s",
                self.title,
                integration_domain,
            )

        else:
            logger.exception(
                "Error migrating entry %s for %s"
                if self._migration_pending
                else "Error setting up entry %s for %s",
                self.title,
                integration_domain,
            )
        return (reason, retry_later)

    async def __async_setup_with_context(
        self,
        hass: HomeAssistant,
        integration: loader.Integration | None,
    ) -> None:
        """Set up an entry, with current_entry set."""
        if integration is None and not (integration := self._integration_for_domain):
            integration = await loader.async_get_integration(hass, self.domain)
            self._integration_for_domain = integration

        # Log setup to the integration logger so it's visible
        # when debug logs are enabled.
        logger = self.logger

        # Only store setup result as state if it was not forwarded.
        if domain_is_integration := self.domain == integration.domain:
            if self.state in (
                ConfigEntryState.LOADED,
                ConfigEntryState.SETUP_IN_PROGRESS,
            ):
                raise OperationNotAllowed(
                    f"The config entry {self.title} ({self.domain}) with entry_id"
                    f" {self.entry_id} cannot be set up because it is already loaded "
                    f"in the {self.state} state"
                )
            if not self.setup_lock.locked():
                raise OperationNotAllowed(
                    f"The config entry {self.title} ({self.domain}) with entry_id"
                    f" {self.entry_id} cannot be set up because it does not hold "
                    "the setup lock"
                )
            self._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

        if self.supports_unload is None:
            self.supports_unload = await support_entry_unload(hass, self.domain)
        if self.supports_remove_device is None:
            self.supports_remove_device = await support_remove_from_device(
                hass, self.domain
            )
        try:
            component = await integration.async_get_component()
        except ImportError as err:
            logger.error(
                "Error importing integration %s to set up %s configuration entry: %s",
                integration.domain,
                self.domain,
                err,
            )
            if domain_is_integration:
                self._async_set_state(
                    hass, ConfigEntryState.SETUP_ERROR, "Import error"
                )
            return

        reason = _SetupErrorReason()

        result = False

        if domain_is_integration:
            try:
                await integration.async_get_platform("config_flow")
            except ImportError as err:
                logger.error(
                    (
                        "Error importing platform config_flow from integration %s to"
                        " set up %s configuration entry: %s"
                    ),
                    integration.domain,
                    self.domain,
                    err,
                )
                self._async_set_state(
                    hass, ConfigEntryState.SETUP_ERROR, "Import error"
                )
                return

            # Perform migration
            try:
                migration_result = await self.async_migrate(hass)
            except (
                asyncio.CancelledError,
                SystemExit,
                Exception,  # noqa: BLE001
            ) as exc:
                reason, retry_later = self.__async_handle_config_entry_setup_error(
                    hass, integration.domain, exc
                )
                if retry_later:
                    return
                migration_result = False

            if not migration_result:
                self._async_set_state(hass, ConfigEntryState.MIGRATION_ERROR, *reason)
                return

            setup_phase = SetupPhases.CONFIG_ENTRY_SETUP
        else:
            setup_phase = SetupPhases.CONFIG_ENTRY_PLATFORM_SETUP

        try:
            with async_start_setup(
                hass, integration=self.domain, group=self.entry_id, phase=setup_phase
            ):
                setup_result: bool | None = await component.async_setup_entry(
                    hass, self
                )  # type: ignore[func-returns-value]

            _async_process_entry_method_result(
                integration.domain, "async_setup_entry", setup_result
            )
            result = True

        except (
            asyncio.CancelledError,
            SystemExit,
            Exception,  # noqa: BLE001
        ) as exc:
            reason, retry_later = self.__async_handle_config_entry_setup_error(
                hass, integration.domain, exc
            )
            if retry_later:
                return

        finally:
            if not result and domain_is_integration:
                await self._async_process_on_unload(hass)

        #
        # After successfully calling async_setup_entry, it is important
        # that this function does not yield to the event loop by using
        # `await` or `async with` or
        # similar until after the state has been set by calling self._async_set_state.
        #
        # Otherwise we risk that any `call_soon`s
        # created by an integration will be executed before the state is set.
        #

        # Only store setup result as state if it was not forwarded.
        if not domain_is_integration:
            return

        self.async_cancel_retry_setup()

        if result:
            self._async_set_state(hass, ConfigEntryState.LOADED, None)
        else:
            self._async_set_state(hass, ConfigEntryState.SETUP_ERROR, *reason)

    @callback
    def _async_setup_again(self, hass: HomeAssistant, *_: Any) -> None:
        """Schedule setup again.

        This method is a callback to ensure that _async_cancel_retry_setup
        is unset as soon as its callback is called.
        """
        self._async_cancel_retry_setup = None
        # Check again when we fire in case shutdown
        # has started so we do not block shutdown
        if not hass.is_stopping:
            hass.async_create_background_task(
                self.async_setup_locked(hass),
                f"config entry retry {self.domain} {self.title}",
                eager_start=True,
            )

    async def async_setup_locked(
        self, hass: HomeAssistant, integration: loader.Integration | None = None
    ) -> None:
        """Set up while holding the setup lock."""
        async with self.setup_lock:
            if self.state is ConfigEntryState.LOADED:
                # If something loaded the config entry while
                # we were waiting for the lock, we should not
                # set it up again.
                _LOGGER.debug(
                    "Not setting up %s (%s %s) again, already loaded",
                    self.title,
                    self.domain,
                    self.entry_id,
                )
                return
            await self.async_setup(hass, integration=integration)

    @callback
    def async_shutdown(self) -> None:
        """Call when Home Assistant is stopping."""
        self.async_cancel_retry_setup()

    @callback
    def async_cancel_retry_setup(self) -> None:
        """Cancel retry setup."""
        if self._async_cancel_retry_setup is not None:
            self._async_cancel_retry_setup()
            self._async_cancel_retry_setup = None

    async def async_unload(
        self, hass: HomeAssistant, *, integration: loader.Integration | None = None
    ) -> bool:
        """Unload an entry.

        Returns if unload is possible and was successful.
        """
        if self.source == SOURCE_IGNORE:
            self._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)
            return True

        if self.state is ConfigEntryState.NOT_LOADED:
            return True

        if not integration and (integration := self._integration_for_domain) is None:
            try:
                integration = await loader.async_get_integration(hass, self.domain)
            except loader.IntegrationNotFound:
                # The integration was likely a custom_component
                # that was uninstalled, or an integration
                # that has been renamed without removing the config
                # entry.
                self._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)
                return True

        component = await integration.async_get_component()

        if domain_is_integration := self.domain == integration.domain:
            if not self.setup_lock.locked():
                raise OperationNotAllowed(
                    f"The config entry {self.title} ({self.domain}) with entry_id"
                    f" {self.entry_id} cannot be unloaded because it does not hold "
                    "the setup lock"
                )

            if not self.state.recoverable:
                return False

            if self.state is not ConfigEntryState.LOADED:
                self.async_cancel_retry_setup()
                self._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)
                return True

        supports_unload = hasattr(component, "async_unload_entry")

        if not supports_unload:
            if domain_is_integration:
                self._async_set_state(
                    hass, ConfigEntryState.FAILED_UNLOAD, "Unload not supported"
                )
            return False

        if domain_is_integration:
            self._async_set_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS, None)

        try:
            unload_result: bool | None = await component.async_unload_entry(hass, self)  # type: ignore[func-returns-value]

            _async_process_entry_method_result(
                integration.domain, "async_unload_entry", unload_result
            )

            # Only do side effects if we unloaded the integration
            if domain_is_integration:
                await self._async_process_on_unload(hass)
                if hasattr(self, "runtime_data"):
                    object.__delattr__(self, "runtime_data")

                self._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)

        except Exception as exc:
            self.logger.exception(
                "Error unloading entry %s for %s", self.title, integration.domain
            )
            if domain_is_integration:
                translation = (
                    (
                        exc.translation_key,
                        exc.translation_placeholders,
                        exc.translation_domain,
                    )
                    if isinstance(exc, HomeAssistantError)
                    else (None, None, None)
                )
                self._async_set_state(
                    hass,
                    ConfigEntryState.FAILED_UNLOAD,
                    str(exc) or "Unknown error",
                    *translation,
                )
            return False

        return True

    async def async_remove(self, hass: HomeAssistant) -> None:
        """Invoke remove callback on component."""
        old_modified_at = self.modified_at
        object.__setattr__(self, "modified_at", utcnow())
        self.clear_state_cache()
        self.clear_storage_cache()

        if self.source == SOURCE_IGNORE:
            return

        if not self.setup_lock.locked():
            raise OperationNotAllowed(
                f"The config entry {self.title} ({self.domain}) with entry_id"
                f" {self.entry_id} cannot be removed because it does not hold "
                "the setup lock"
            )

        if self.sandbox is not None:
            # The integration's data is in the sandbox, so its cleanup must not
            # run here.
            if (router := hass.config_entries.router) is not None:
                await router.async_remove_entry(self)
            return

        if not (integration := self._integration_for_domain):
            try:
                integration = await loader.async_get_integration(hass, self.domain)
            except loader.IntegrationNotFound:
                # The integration was likely a custom_component
                # that was uninstalled, or an integration
                # that has been renamed without removing the config
                # entry.
                return

        component = await integration.async_get_component()
        if not hasattr(component, "async_remove_entry"):
            return
        try:
            await component.async_remove_entry(hass, self)
        except Exception:
            self.logger.exception(
                "Error calling entry remove callback %s for %s",
                self.title,
                integration.domain,
            )
            # Restore modified_at
            object.__setattr__(self, "modified_at", old_modified_at)

    @callback
    def _async_set_state(
        self,
        hass: HomeAssistant,
        state: ConfigEntryState,
        reason: str | None,
        error_reason_translation_key: str | None = None,
        error_reason_translation_placeholders: dict[str, str] | None = None,
        error_reason_translation_domain: str | None = None,
    ) -> None:
        """Set the state of the config entry."""
        if state not in NO_RESET_TRIES_STATES:
            self._tries = 0
        _setter = object.__setattr__
        _setter(self, "state", state)
        _setter(self, "reason", reason)
        _setter(
            self, "error_reason_translation_domain", error_reason_translation_domain
        )
        _setter(self, "error_reason_translation_key", error_reason_translation_key)
        _setter(
            self,
            "error_reason_translation_placeholders",
            error_reason_translation_placeholders,
        )
        self.clear_state_cache()
        # Storage cache is not cleared here because the state is not stored
        # in storage and we do not want to clear the cache on every state change
        # since state changes are frequent.
        async_dispatcher_send_internal(
            hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.UPDATED, self
        )

        self._async_process_on_state_change()

    async def async_migrate(self, hass: HomeAssistant) -> bool:
        """Migrate an entry.

        Returns:
            True: if the config entry is up-to-date or has been migrated.
            False: otherwise.

        Raises:
            Exception: Driven by the integration being migrated.
        """
        self._migration_pending = True
        if not await self._async_migrate(hass):
            return False
        self._migration_pending = False
        self._migrated = True
        return True

    @callback
    def _async_check_flow_update(self) -> str | None:
        """Check if flows may update the entry, return the abort reason if not.

        Flows store config entry data in the current format. An entry which is
        disabled or was not set up may be missing migrations, including those done
        in setup without a version bump.
        """
        if self.disabled_by:
            return "entry_disabled"
        if self._migration_pending:
            return "entry_not_migrated"
        if self._migrated:
            return None
        handler = HANDLERS.get(self.domain)
        while isinstance(handler, functools.partial):
            handler = handler.func  # type: ignore[unreachable]
        if handler is not None and (self.version, self.minor_version) != (
            handler.VERSION,
            handler.MINOR_VERSION,
        ):
            return "entry_not_migrated"
        return None

    async def _async_migrate(self, hass: HomeAssistant) -> bool:
        """Migrate an entry, see async_migrate."""
        if (handler := HANDLERS.get(self.domain)) is None:
            self.logger.error(
                "Flow handler not found for entry %s for %s", self.title, self.domain
            )
            return False
        # Handler may be a partial
        # Keep for backwards compatibility
        # https://github.com/home-assistant/core/pull/67087#discussion_r812559950
        while isinstance(handler, functools.partial):
            handler = handler.func  # type: ignore[unreachable]

        same_major_version = self.version == handler.VERSION
        if same_major_version and self.minor_version == handler.MINOR_VERSION:
            return True

        if self.version > handler.VERSION:
            self.logger.error(
                "Config entry %s for %s has version %s which is higher than the"
                " current version %s",
                self.title,
                self.domain,
                self.version,
                handler.VERSION,
            )
            return False

        if not (integration := self._integration_for_domain):
            integration = await loader.async_get_integration(hass, self.domain)
        component = await integration.async_get_component()
        supports_migrate = hasattr(component, "async_migrate_entry")
        if not supports_migrate:
            if same_major_version:
                return True
            self.logger.error(
                "Migration handler not found for entry %s for %s",
                self.title,
                self.domain,
            )
            return False

        migration_result: bool | None = await component.async_migrate_entry(hass, self)  # type: ignore[func-returns-value]
        _async_process_entry_method_result(
            integration.domain, "async_migrate_entry", migration_result
        )
        hass.config_entries._async_schedule_save()  # noqa: SLF001
        return True

    def add_update_listener(self, listener: UpdateListenerType) -> CALLBACK_TYPE:
        """Listen for when entry is updated.

        Returns function to unlisten.
        """
        self.update_listeners.append(listener)
        return lambda: self.update_listeners.remove(listener)

    def as_dict(self) -> dict[str, Any]:
        """Return dictionary version of this entry."""
        result: dict[str, Any] = {
            "created_at": self.created_at.isoformat(),
            "data": dict(self.data),
            "discovery_keys": dict(self.discovery_keys),
            "disabled_by": self.disabled_by,
            "domain": self.domain,
            "entry_id": self.entry_id,
            "minor_version": self.minor_version,
            "modified_at": self.modified_at.isoformat(),
            "options": dict(self.options),
            "pref_disable_new_entities": self.pref_disable_new_entities,
            "pref_disable_polling": self.pref_disable_polling,
            "source": self.source,
            "subentries": [subentry.as_dict() for subentry in self.subentries.values()],
            "title": self.title,
            "unique_id": self.unique_id,
            "version": self.version,
        }
        # Omit placement for local entries to preserve their storage representation.
        if self.sandbox is not None:
            result["sandbox"] = self.sandbox
        return result

    @callback
    def async_on_unload(
        self, func: Callable[[], Coroutine[Any, Any, None] | None]
    ) -> None:
        """Add a function to call when config entry is unloaded."""
        if self._on_unload is None:
            self._on_unload = []
        self._on_unload.append(func)

    async def _async_process_on_unload(self, hass: HomeAssistant) -> None:
        """Process the on_unload callbacks and wait for pending tasks."""
        if self._on_unload is not None:
            while self._on_unload:
                if job := self._on_unload.pop()():
                    self.async_create_task(hass, job, eager_start=True)

        if self._tasks or self._background_tasks:
            cancel_message = f"Config entry {self.title} with {self.domain} unloading"
            for task in self._background_tasks:
                task.cancel(cancel_message)

            _, pending = await asyncio.wait(
                [*self._tasks, *self._background_tasks], timeout=10
            )

            for task in pending:
                self.logger.warning(
                    "Unloading %s (%s) config entry. Task %s did not complete in time",
                    self.title,
                    self.domain,
                    task,
                )

        if (dev_reg := hass.data.get(dr.DATA_REGISTRY)) is not None:
            dev_reg.async_config_entry_unloaded(self.entry_id)

    @callback
    def async_on_state_change(self, func: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Add a function to call when a config entry changes its state.

        Note: async_on_unload listeners are called before the state is changed to
        NOT_LOADED when unloading a config entry. This means the passed function
        will not be called after a config entry has been unloaded, the last call
        will be after the state is changed to UNLOAD_IN_PROGRESS.
        """
        if self._on_state_change is None:
            self._on_state_change = []
        self._on_state_change.append(func)
        return lambda: cast(list, self._on_state_change).remove(func)

    def _async_process_on_state_change(self) -> None:
        """Process the on_state_change callbacks and wait for pending tasks."""
        if self._on_state_change is None:
            return
        for func in self._on_state_change:
            try:
                func()
            except Exception:
                self.logger.exception(
                    "Error calling on_state_change callback for %s (%s)",
                    self.title,
                    self.domain,
                )

    @callback
    def async_start_reauth(
        self,
        hass: HomeAssistant,
        context: ConfigFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Start a reauth flow.

        Does nothing while a migration of the entry is in progress or has failed.
        """
        if self._migration_pending:
            # Reauth flows assume post-migration config entry state
            self.logger.debug(
                "Not starting reauth flow for %s (%s), the entry is not migrated",
                self.title,
                self.domain,
            )
            return
        # We will check this again in the task when we hold the lock,
        # but we also check it now to try to avoid creating the task.
        if any(self.async_get_active_flows(hass, {SOURCE_RECONFIGURE, SOURCE_REAUTH})):
            # Reauth or Reconfigure flow already in progress for this entry
            return
        hass.async_create_task(
            self._async_init_reauth(hass, context, data),
            f"config entry reauth {self.title} {self.domain} {self.entry_id}",
            eager_start=True,
        )

    @callback
    def async_start_reauth_if_available(
        self,
        hass: HomeAssistant,
        context: ConfigFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Start a reauth flow only if the integration implements one."""
        handler = HANDLERS.get(self.domain)
        if handler is None or not hasattr(handler, "async_step_reauth"):
            return
        self.async_start_reauth(hass, context, data)

    async def _async_init_reauth(
        self,
        hass: HomeAssistant,
        context: ConfigFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Start a reauth flow."""
        async with self._reauth_lock:
            if any(
                self.async_get_active_flows(hass, {SOURCE_RECONFIGURE, SOURCE_REAUTH})
            ):
                # Reauth or Reconfigure flow already in progress for this entry
                return
            result = await hass.config_entries.flow.async_init(
                self.domain,
                context=ConfigFlowContext(
                    source=SOURCE_REAUTH,
                    entry_id=self.entry_id,
                    title_placeholders={"name": self.title},
                    unique_id=self.unique_id,
                )
                | (context or {}),
                data=self.data | (data or {}),
            )
        if result["type"] not in FLOW_NOT_COMPLETE_STEPS:
            return

        # Create an issue, there's no need to hold the lock when doing that
        issue_id = f"config_entry_reauth_{self.domain}_{self.entry_id}"
        ir.async_create_issue(
            hass,
            HOMEASSISTANT_DOMAIN,
            issue_id,
            config_entry_id=self.entry_id,
            data={"flow_id": result["flow_id"]},
            is_fixable=False,
            issue_domain=self.domain,
            severity=ir.IssueSeverity.ERROR,
            translation_key="config_entry_reauth",
            translation_placeholders={"name": self.title},
        )

    @callback
    def _async_delete_stale_reauth_issue(self, hass: HomeAssistant) -> None:
        """Delete the reauth issue unless a reauth flow is active or starting."""
        if (
            # The issue is hidden, keep it for when the entry is enabled again
            self.disabled_by
            or self._reauth_lock.locked()
            or any(self.async_get_active_flows(hass, {SOURCE_REAUTH}))
        ):
            return
        ir.async_delete_issue(
            hass,
            HOMEASSISTANT_DOMAIN,
            f"config_entry_reauth_{self.domain}_{self.entry_id}",
        )

    @callback
    def async_get_active_flows(
        self, hass: HomeAssistant, sources: set[str]
    ) -> Generator[ConfigFlowResult]:
        """Get any active flows of certain sources for this entry."""
        return (
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(
                self.domain,
                match_context={"entry_id": self.entry_id},
                include_uninitialized=True,
            )
            if flow["context"].get("source") in sources
        )

    @callback
    def async_create_task[_R](
        self,
        hass: HomeAssistant,
        target: Coroutine[Any, Any, _R],
        name: str | None = None,
        eager_start: bool = True,
    ) -> asyncio.Task[_R]:
        """Create a task from within the event loop.

        This method must be run in the event loop.

        target: target to call.
        """
        task = hass.async_create_task_internal(
            target, f"{name} {self.title} {self.domain} {self.entry_id}", eager_start
        )
        if eager_start and task.done():
            return task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.remove)

        return task

    @callback
    def async_create_background_task[_R](
        self,
        hass: HomeAssistant,
        target: Coroutine[Any, Any, _R],
        name: str,
        eager_start: bool = True,
    ) -> asyncio.Task[_R]:
        """Create a background task tied to the config entry lifecycle.

        Background tasks are automatically canceled when config entry is unloaded.

        A background task is different from a normal task:

          - Will not block startup
          - Will be automatically cancelled on shutdown
          - Calls to async_block_till_done will not wait for completion

        This method must be run in the event loop.
        """
        task = hass.async_create_background_task(target, name, eager_start)
        if task.done():
            return task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.remove)
        return task


current_entry: ContextVar[ConfigEntry | None] = ContextVar(
    "current_entry", default=None
)


class FlowCancelledError(Exception):
    """Error to indicate that a flow has been cancelled."""


class ConfigEntriesFlowManager(
    data_entry_flow.FlowManager[ConfigFlowContext, ConfigFlowResult]
):
    """Manage all the config entry flows that are in progress."""

    _flow_result = ConfigFlowResult

    def __init__(
        self,
        hass: HomeAssistant,
        config_entries: ConfigEntries,
        hass_config: ConfigType,
    ) -> None:
        """Initialize the config entry flow manager."""
        super().__init__(hass)
        self.config_entries = config_entries
        self._hass_config = hass_config
        self._pending_import_flows: defaultdict[
            str, dict[str, asyncio.Future[None]]
        ] = defaultdict(dict)
        self._initialize_futures: defaultdict[str, set[asyncio.Future[None]]] = (
            defaultdict(set)
        )
        self._discovery_event_debouncer = Debouncer[None](
            hass,
            _LOGGER,
            cooldown=DISCOVERY_COOLDOWN,
            immediate=True,
            function=self._async_fire_discovery_event,
            background=True,
        )
        self._flow_subscriptions: list[Callable[[str, str], None]] = []
        # Reauth flows aborted by core, whose issue must outlive the flow
        self._reauth_issue_kept_flow_ids: set[str] = set()

    async def async_wait_import_flow_initialized(self, handler: str) -> None:
        """Wait till all import flows in progress are initialized."""
        if not (current := self._pending_import_flows.get(handler)):
            return

        await asyncio.wait(current.values())

    @override
    async def async_init(
        self,
        handler: str,
        *,
        context: ConfigFlowContext | None = None,
        data: Any = None,
    ) -> ConfigFlowResult:
        """Start a configuration flow."""
        if not context or "source" not in context:
            raise KeyError("Context not set or doesn't have a source set")

        # reauth/reconfigure flows should be linked to a config entry
        if (source := context["source"]) in {
            SOURCE_REAUTH,
            SOURCE_RECONFIGURE,
        } and "entry_id" not in context:
            raise HomeAssistantError(
                f"Cannot initialize a {source} flow without a link to the config entry"
            )

        flow_id = ulid_util.secure_ulid_now()

        if source == SOURCE_RECONFIGURE and (
            entry := self.config_entries.async_get_entry(context["entry_id"])
        ):
            await _async_load_update_handler(self.hass, entry, self._hass_config)
            if reason := entry._async_check_flow_update():  # noqa: SLF001
                return ConfigFlowResult(
                    type=data_entry_flow.FlowResultType.ABORT,
                    flow_id=flow_id,
                    handler=handler,
                    reason=reason,
                    translation_domain=HOMEASSISTANT_DOMAIN,
                )

        # Avoid starting a config flow on an integration that only supports
        # a single config entry, but which already has an entry
        if (
            source not in {SOURCE_IGNORE, SOURCE_REAUTH, SOURCE_RECONFIGURE}
            and (
                self.config_entries.async_has_entries(handler, include_ignore=False)
                or (
                    self.config_entries.async_has_entries(handler, include_ignore=True)
                    and source != SOURCE_USER
                )
            )
            and await _support_single_config_entry_only(self.hass, handler)
        ):
            return ConfigFlowResult(
                type=data_entry_flow.FlowResultType.ABORT,
                flow_id=flow_id,
                handler=handler,
                reason="single_instance_allowed",
                translation_domain=HOMEASSISTANT_DOMAIN,
            )

        loop = self.hass.loop

        if source == SOURCE_IMPORT:
            self._pending_import_flows[handler][flow_id] = loop.create_future()

        cancel_init_future = loop.create_future()
        handler_init_futures = self._initialize_futures[handler]
        handler_init_futures.add(cancel_init_future)
        try:
            async with interrupt(
                cancel_init_future,
                FlowCancelledError,
                "Config entry initialize canceled: Home Assistant is shutting down",
            ):
                flow, result = await self._async_init(flow_id, handler, context, data)
        except FlowCancelledError as ex:
            raise asyncio.CancelledError from ex
        finally:
            handler_init_futures.remove(cancel_init_future)
            if not handler_init_futures:
                del self._initialize_futures[handler]
            if handler in self._pending_import_flows:
                self._pending_import_flows[handler].pop(flow_id, None)
                if not self._pending_import_flows[handler]:
                    del self._pending_import_flows[handler]

        # Flows can abort or create an entry in their initial step, we do not want to
        # fire a discovery event if no flow is actually in progress
        flow_completed = result["type"] in {
            data_entry_flow.FlowResultType.ABORT,
            data_entry_flow.FlowResultType.CREATE_ENTRY,
        }

        if not flow_completed and source in DISCOVERY_SOURCES:
            # Fire discovery event
            await self._discovery_event_debouncer.async_call()

        if not flow_completed and source in DISCOVERY_SOURCES | {SOURCE_REAUTH}:
            # Notify listeners that a flow is created
            for subscription in self._flow_subscriptions:
                subscription("added", flow.flow_id)

        return result

    @override
    async def _async_configure(
        self, flow_id: str, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Continue a configuration flow.

        Mark the flow as dismiss protected since the user has interacted
        with it. This prevents discovery sources from aborting the flow
        while the user is actively configuring it.
        """
        if (flow := self._progress.get(flow_id)) and flow.context.get(
            "source"
        ) in DISCOVERY_SOURCES:
            flow.context["dismiss_protected"] = True
        return await super()._async_configure(flow_id, user_input)

    async def _async_init(
        self,
        flow_id: str,
        handler: str,
        context: ConfigFlowContext,
        data: Any,
    ) -> tuple[ConfigFlow, ConfigFlowResult]:
        """Run the init in a task to allow it to be canceled at shutdown."""
        flow = await self.async_create_flow(handler, context=context, data=data)
        flow.hass = self.hass
        flow.handler = handler
        flow.flow_id = flow_id
        flow.context = context
        flow.init_data = data
        self._async_add_flow_progress(flow)
        try:
            result = await self._async_handle_step(flow, flow.init_step, data)
        except BaseException:
            # The caller never gets the flow id of a flow that fails to start.
            if flow.flow_id in self._progress:
                self._async_remove_flow_progress(flow.flow_id)
            raise
        finally:
            self._set_pending_import_done(flow)
        return flow, result

    def _set_pending_import_done(self, flow: ConfigFlow) -> None:
        """Set pending import flow as done."""
        if (
            (handler_import_flows := self._pending_import_flows.get(flow.handler))
            and (init_done := handler_import_flows.get(flow.flow_id))
            and not init_done.done()
        ):
            init_done.set_result(None)

    @callback
    def async_shutdown(self) -> None:
        """Cancel any initializing flows."""
        for future_list in self._initialize_futures.values():
            for future in future_list:
                future.set_result(None)
        self._discovery_event_debouncer.async_shutdown()

    @callback
    @override
    def async_flow_removed(
        self,
        flow: data_entry_flow.FlowHandler[ConfigFlowContext, ConfigFlowResult],
    ) -> None:
        """Handle a removed config flow."""
        flow = cast(ConfigFlow, flow)

        # Clean up issue if this is a reauth flow
        if flow.context["source"] == SOURCE_REAUTH:
            if flow.flow_id in self._reauth_issue_kept_flow_ids:
                self._reauth_issue_kept_flow_ids.discard(flow.flow_id)
                return
            if (entry_id := flow.context.get("entry_id")) is not None:
                # The config entry's domain is flow.handler
                issue_id = f"config_entry_reauth_{flow.handler}_{entry_id}"
                ir.async_delete_issue(self.hass, HOMEASSISTANT_DOMAIN, issue_id)

    def _async_validate_next_flow(
        self,
        result: ConfigFlowResult,
    ) -> None:
        """Validate `next_flow` in result if provided."""
        if (next_flow := result.get("next_flow")) is None:
            return
        flow_type, flow_id = next_flow
        if flow_type not in FlowType:
            raise HomeAssistantError(f"Invalid flow type: {flow_type}")
        if flow_type == FlowType.CONFIG_FLOW:
            # Raises UnknownFlow if the flow does not exist.
            self.hass.config_entries.flow.async_get(flow_id)
        if flow_type == FlowType.OPTIONS_FLOW:
            # Raises UnknownFlow if the flow does not exist.
            self.hass.config_entries.options.async_get(flow_id)
        if flow_type == FlowType.CONFIG_SUBENTRIES_FLOW:
            # Raises UnknownFlow if the flow does not exist.
            self.hass.config_entries.subentries.async_get(flow_id)

    @override
    async def async_finish_flow(
        self,
        flow: data_entry_flow.FlowHandler[ConfigFlowContext, ConfigFlowResult],
        result: ConfigFlowResult,
    ) -> ConfigFlowResult:
        """Finish a config flow and add an entry.

        This method is called when a flow step returns FlowResultType.ABORT or
        FlowResultType.CREATE_ENTRY.
        """
        flow = cast(ConfigFlow, flow)

        if result["type"] is not data_entry_flow.FlowResultType.CREATE_ENTRY:
            # If there's a config entry with a matching unique ID,
            # update the discovery key.
            if (
                (discovery_key := flow.context.get("discovery_key"))
                and (unique_id := flow.unique_id) is not None
                and (
                    entry := self.config_entries.async_entry_for_domain_unique_id(
                        result["handler"], unique_id
                    )
                )
                and discovery_key
                not in (
                    known_discovery_keys := entry.discovery_keys.get(
                        discovery_key.domain, ()
                    )
                )
            ):
                new_discovery_keys = MappingProxyType(
                    entry.discovery_keys
                    | {
                        discovery_key.domain: tuple(
                            [*known_discovery_keys, discovery_key][-10:]
                        )
                    }
                )
                entry.logger.debug(
                    "Updating discovery keys for %s entry %s %s -> %s",
                    entry.domain,
                    unique_id,
                    entry.discovery_keys,
                    new_discovery_keys,
                )
                self.config_entries.async_update_entry(
                    entry, discovery_keys=new_discovery_keys
                )

            self._async_validate_next_flow(result)
            return result

        # Mark the step as done.
        # We do this to avoid a circular dependency where async_finish_flow sets up a
        # new entry, which needs the integration to be set up, which is waiting for
        # init to be done.
        self._set_pending_import_done(flow)

        # Avoid adding a config entry for an integration
        # that only supports a single config entry, but already has an entry
        if (
            self.config_entries.async_has_entries(flow.handler, include_ignore=False)
            and await _support_single_config_entry_only(self.hass, flow.handler)
            and flow.context["source"] != SOURCE_IGNORE
        ):
            return ConfigFlowResult(
                type=data_entry_flow.FlowResultType.ABORT,
                flow_id=flow.flow_id,
                handler=flow.handler,
                reason="single_instance_allowed",
                translation_domain=HOMEASSISTANT_DOMAIN,
            )

        # Check if config entry exists with unique ID. Unload it.
        existing_entry = None

        # Abort all flows in progress with same unique ID
        # or the default discovery ID
        for progress_flow in self.async_progress_by_handler(flow.handler):
            progress_unique_id = progress_flow["context"].get("unique_id")
            progress_flow_id = progress_flow["flow_id"]

            if progress_flow_id != flow.flow_id and (
                (flow.unique_id and progress_unique_id == flow.unique_id)
                or progress_unique_id == DEFAULT_DISCOVERY_UNIQUE_ID
            ):
                self.async_abort(progress_flow_id)
                continue

            # Abort any flows in progress for the same handler
            # when integration allows only one config entry
            if (
                progress_flow_id != flow.flow_id
                and await _support_single_config_entry_only(self.hass, flow.handler)
            ):
                self.async_abort(progress_flow_id)

        if flow.unique_id is not None:
            # Reset unique ID when the default discovery ID has been used
            if flow.unique_id == DEFAULT_DISCOVERY_UNIQUE_ID:
                await flow.async_set_unique_id(None)

            # Find existing entry.
            existing_entry = self.config_entries.async_entry_for_domain_unique_id(
                result["handler"], flow.unique_id
            )

        if existing_entry is not None and existing_entry.source != SOURCE_IGNORE:
            # This causes the old entry to be removed and replaced, when the flow
            # should instead be aborted.
            # In case of manual flows, integrations should implement options, reauth,
            # reconfigure to allow the user to change settings.
            # In case of non user visible flows, the integration should optionally
            # update the existing entry before aborting.
            # see https://contributors.home-assistant.io/blog/2025/03/01/config-flow-unique-id/
            report_usage(
                "creates a config entry when another entry with the same unique ID "
                "exists",
                breaks_in_ha_version="2026.3",
                core_behavior=ReportBehavior.LOG,
                core_integration_behavior=ReportBehavior.LOG,
                custom_integration_behavior=ReportBehavior.LOG,
                integration_domain=flow.handler,
            )

        # Unload the entry before setting up the new one.
        if existing_entry is not None and existing_entry.state.recoverable:
            await self.config_entries.async_unload(existing_entry.entry_id)

        discovery_key = flow.context.get("discovery_key")
        discovery_keys = (
            MappingProxyType({discovery_key.domain: (discovery_key,)})
            if discovery_key
            else MappingProxyType({})
        )
        entry = ConfigEntry(
            data=result["data"],
            discovery_keys=discovery_keys,
            domain=result["handler"],
            minor_version=result["minor_version"],
            options=result["options"],
            sandbox=result.get("sandbox"),
            source=flow.context["source"],
            subentries_data=result["subentries"],
            title=result["title"],
            unique_id=flow.unique_id,
            version=result["version"],
        )

        if existing_entry is not None:
            # Unload and remove the existing entry, but don't clean up devices and
            # entities until the new entry is added
            await self.config_entries._async_remove(existing_entry.entry_id)  # noqa: SLF001
        await self.config_entries.async_add(entry)

        if existing_entry is not None:
            # Clean up devices and entities belonging to the existing entry
            # which are not present in the new entry
            self.config_entries._async_clean_up(existing_entry)  # noqa: SLF001

        result["result"] = entry
        if not existing_entry:
            result = await flow.async_on_create_entry(result)
            self._async_validate_next_flow(result)

        return result

    @override
    async def async_create_flow(
        self,
        handler_key: str,
        *,
        context: ConfigFlowContext | None = None,
        data: Any = None,
    ) -> ConfigFlow:
        """Create a flow for specified handler.

        Handler key is the domain of the component that we want to set up.
        """
        if not context or "source" not in context:
            raise KeyError("Context not set or doesn't have a source set")

        if (router := self.config_entries.router) is not None and (
            flow := await router.async_create_flow(
                handler_key, context=context, data=data
            )
        ) is not None:
            flow.init_step = context["source"]
            return flow

        handler = await _async_get_flow_handler(
            self.hass, handler_key, self._hass_config
        )
        flow = handler()
        flow.init_step = context["source"]
        return flow

    @callback
    def _async_fire_discovery_event(self) -> None:
        """Fire discovery event."""
        # async_fire_internal is used here because this is only
        # called from the Debouncer so we know the usage is safe
        self.hass.bus.async_fire_internal(EVENT_FLOW_DISCOVERED)

    @callback
    def async_has_matching_discovery_flow(
        self, handler: str, match_context: ConfigFlowContext, data: Any
    ) -> bool:
        """Check if an existing matching discovery flow is in progress.

        A flow with the same handler, context, and data.

        If match_context is passed, only return flows with a context that is a
        superset of match_context.
        """
        if not (flows := self._handler_progress_index.get(handler)):
            return False
        match_items = match_context.items()
        for progress in flows:
            if match_items <= progress.context.items() and progress.init_data == data:
                return True
        return False

    @callback
    def async_dismiss_discovery_flows(
        self, init_data_type: type, matcher: Callable[[Any], bool]
    ) -> None:
        """Abort discovery flows for a thing that is no longer reachable.

        Flows the user has started interacting with are left alone, because a
        device often stops answering discovery precisely because it is being
        paired.
        """
        for flow in self.async_progress_by_init_data_type(init_data_type, matcher):
            if flow["context"].get("dismiss_protected"):
                continue
            self.async_abort(flow["flow_id"])

    @callback
    def async_has_matching_flow(self, flow: ConfigFlow) -> bool:
        """Check if an existing matching flow is in progress."""
        if not (flows := self._handler_progress_index.get(flow.handler)):
            return False
        for other_flow in set(flows):
            if other_flow is not flow and flow.is_matching(other_flow):  # type: ignore[arg-type]
                return True
        return False

    @callback
    def async_subscribe_flow(
        self, listener: Callable[[str, str], None]
    ) -> CALLBACK_TYPE:
        """Subscribe to non user initiated flow init or remove."""
        self._flow_subscriptions.append(listener)
        return lambda: self._flow_subscriptions.remove(listener)

    @callback
    @override
    def _async_remove_flow_progress(self, flow_id: str) -> None:
        """Remove a flow from in progress."""
        flow = self._progress.get(flow_id)
        super()._async_remove_flow_progress(flow_id)
        # Fire remove event for initialized non user initiated flows
        if (
            not flow
            or flow.cur_step is None
            or flow.source not in (DISCOVERY_SOURCES | {SOURCE_REAUTH})
        ):
            return
        for listeners in self._flow_subscriptions:
            listeners("removed", flow_id)


class ConfigEntryItems(UserDict[str, ConfigEntry]):
    """Container for config items, maps config_entry_id -> entry.

    Maintains two additional indexes:
    - domain -> list[ConfigEntry]
    - domain -> unique_id -> ConfigEntry
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the container."""
        super().__init__()
        self._hass = hass
        self._domain_index: dict[str, list[ConfigEntry]] = {}
        self._domain_unique_id_index: dict[str, dict[str, list[ConfigEntry]]] = {}

    @override
    def values(self) -> ValuesView[ConfigEntry]:
        """Return the underlying values to avoid __iter__ overhead."""
        return self.data.values()

    @override
    def __setitem__(self, entry_id: str, entry: ConfigEntry) -> None:
        """Add an item."""
        data = self.data
        self.check_unique_id(entry)
        if entry_id in data:
            # This is likely a bug in a test that is adding the same
            # entry twice. In the future, once we have fixed the tests,
            # this will raise HomeAssistantError.
            entry.logger.error("An entry with the id %s already exists", entry_id)
            self._unindex_entry(entry_id)
        data[entry_id] = entry
        self._index_entry(entry)

    def check_unique_id(self, entry: ConfigEntry) -> None:
        """Check config entry unique id.

        For a string unique id (this is the correct case): return
        For a hashable non string unique id: log warning
        For a non-hashable unique id: raise error
        """
        if (unique_id := entry.unique_id) is None:
            return
        if isinstance(unique_id, str):
            # Unique id should be a string
            return
        if isinstance(unique_id, Hashable):  # type: ignore[unreachable]
            # Checks for other non-string was added in HA Core 2024.10
            # In HA Core 2025.10, we should remove the error and instead fail
            report_issue = async_suggest_report_issue(
                self._hass, integration_domain=entry.domain
            )
            entry.logger.error(
                (
                    "Config entry '%s' from integration %s has an invalid unique_id"
                    " '%s' of type %s when a string is expected, please %s"
                ),
                entry.title,
                entry.domain,
                entry.unique_id,
                type(entry.unique_id).__name__,
                report_issue,
            )
        else:
            # Guard against integrations using unhashable unique_id
            # In HA Core 2024.11, the guard was changed from warning to failing
            raise HomeAssistantError(
                f"The entry unique id {unique_id} is not a string."
            )

    def _index_entry(self, entry: ConfigEntry) -> None:
        """Index an entry."""
        self.check_unique_id(entry)
        self._domain_index.setdefault(entry.domain, []).append(entry)
        if entry.unique_id is not None:
            self._domain_unique_id_index.setdefault(entry.domain, {}).setdefault(
                entry.unique_id, []
            ).append(entry)

    def _unindex_entry(self, entry_id: str) -> None:
        """Unindex an entry."""
        entry = self.data[entry_id]
        domain = entry.domain
        self._domain_index[domain].remove(entry)
        if not self._domain_index[domain]:
            del self._domain_index[domain]
        if (unique_id := entry.unique_id) is not None:
            self._domain_unique_id_index[domain][unique_id].remove(entry)
            if not self._domain_unique_id_index[domain][unique_id]:
                del self._domain_unique_id_index[domain][unique_id]
            if not self._domain_unique_id_index[domain]:
                del self._domain_unique_id_index[domain]

    @override
    def __delitem__(self, entry_id: str) -> None:
        """Remove an item."""
        self._unindex_entry(entry_id)
        super().__delitem__(entry_id)

    def update_unique_id(self, entry: ConfigEntry, new_unique_id: str | None) -> None:
        """Update unique id for an entry.

        This method mutates the entry with the new unique id and updates the indexes.
        """
        entry_id = entry.entry_id
        self._unindex_entry(entry_id)
        self.check_unique_id(entry)
        object.__setattr__(entry, "unique_id", new_unique_id)
        self._index_entry(entry)
        entry.clear_state_cache()
        entry.clear_storage_cache()

    def get_entries_for_domain(self, domain: str) -> list[ConfigEntry]:
        """Get entries for a domain."""
        return self._domain_index.get(domain, [])

    def get_entry_by_domain_and_unique_id(
        self, domain: str, unique_id: str
    ) -> ConfigEntry | None:
        """Get entry by domain and unique id."""
        if unique_id is None:
            return None  # type: ignore[unreachable]
        if not isinstance(unique_id, Hashable):
            raise HomeAssistantError(
                f"The entry unique id {unique_id} is not a string."
            )
        entries = self._domain_unique_id_index.get(domain, {}).get(unique_id)
        if not entries:
            return None
        return entries[0]


class ConfigEntryStore(storage.Store[dict[str, list[dict[str, Any]]]]):
    """Class to help storing config entry data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize storage class."""
        super().__init__(
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            minor_version=STORAGE_VERSION_MINOR,
            owner=HOMEASSISTANT_DOMAIN,
        )

    @override
    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Migrate to the new version."""
        data = old_data
        if old_major_version == 1:
            if old_minor_version < 2:
                # Version 1.2 implements migration and freezes the available keys
                for entry in data["entries"]:
                    # Populate keys which were introduced before version 1.2

                    pref_disable_new_entities = entry.get("pref_disable_new_entities")
                    if pref_disable_new_entities is None and "system_options" in entry:
                        pref_disable_new_entities = entry.get("system_options", {}).get(
                            "disable_new_entities"
                        )

                    entry.setdefault("disabled_by", entry.get("disabled_by"))
                    entry.setdefault("minor_version", entry.get("minor_version", 1))
                    entry.setdefault("options", entry.get("options", {}))
                    entry.setdefault(
                        "pref_disable_new_entities", pref_disable_new_entities
                    )
                    entry.setdefault(
                        "pref_disable_polling", entry.get("pref_disable_polling")
                    )
                    entry.setdefault("unique_id", entry.get("unique_id"))

            if old_minor_version < 3:
                # Version 1.3 adds the created_at and modified_at fields
                created_at = utc_from_timestamp(0).isoformat()
                for entry in data["entries"]:
                    entry["created_at"] = entry["modified_at"] = created_at

            if old_minor_version < 4:
                # Version 1.4 adds discovery_keys
                for entry in data["entries"]:
                    entry["discovery_keys"] = {}

            if old_minor_version < 5:
                # Version 1.4 adds config subentries
                for entry in data["entries"]:
                    entry.setdefault("subentries", entry.get("subentries", {}))

        if old_major_version > 1:
            raise NotImplementedError
        return data


class ConfigEntryRouter(Protocol):
    """Hook protocol for routing config flows and entry setup elsewhere.

    Currently used by `sandbox` to divert flows and config-entry setup to
    a sandbox subprocess. Each method returns ``None`` to fall through to
    the default behaviour and a concrete value to take over.
    """

    def is_remote_domain(self, domain: str) -> bool:
        """Return if the integration's code must not be imported in this process.

        This method must be thread-safe, as the import executor calls it.
        """

    async def async_setup_component(self, domain: str) -> bool | None:
        """Set up a component remotely, or return None for normal local setup."""

    async def async_create_flow(
        self,
        handler_key: str,
        *,
        context: ConfigFlowContext,
        data: Any,
    ) -> ConfigFlow | None:
        """Return a flow handler that will run the flow, or None to fall through."""

    async def async_create_subentry_flow(
        self, entry: ConfigEntry, subentry_type: str
    ) -> ConfigSubentryFlow | None:
        """Return a remote subentry flow, or None for local execution."""

    async def async_create_options_flow(self, entry: ConfigEntry) -> OptionsFlow | None:
        """Return a remote options flow, or None for local execution."""

    async def async_setup_entry(self, entry: ConfigEntry) -> bool | None:
        """Set up the entry remotely.

        Return True on success (core marks the entry LOADED) or None to
        fall through to the default setup. Raise ConfigEntryError on
        failure — core marks the entry SETUP_ERROR with the message. Raise
        ConfigEntryNotReady to have core retry the setup later.
        The router must not mutate entry state itself.
        """

    async def async_unload_entry(self, entry: ConfigEntry) -> bool | None:
        """Unload the entry remotely.

        Return True on success (core marks the entry NOT_LOADED) or None
        to fall through to the default unload. Raise ConfigEntryError if
        the entry cannot be unloaded — core leaves the entry state (and
        the loaded remote entry) untouched.
        """

    async def async_remove_entry(self, entry: ConfigEntry) -> None:
        """Run the integration's cleanup for a remote entry that was deleted."""

    async def async_remove_config_entry_device(
        self, entry: ConfigEntry, device: dr.DeviceEntry | dr.ChildDeviceEntry
    ) -> bool | None:
        """Ask a remote integration whether a device may be removed.

        Return None to ask the integration locally.
        """

    @callback
    def async_get_diagnostics_support(
        self,
    ) -> Mapping[str, tuple[bool, bool, list[str]]]:
        """Return the diagnostics that remote domains offer.

        The values say if there are entry and device diagnostics, and which keys
        to redact in issues.
        """

    async def async_get_diagnostics(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device: dr.DeviceEntry | dr.ChildDeviceEntry | None = None,
    ) -> Mapping[str, Any]:
        """Return the diagnostics of a remote entry or one of its devices."""


def _json_default_repr(obj: Any) -> Any:
    """Encode objects which can't be serialized to JSON as their repr."""
    try:
        return json_encoder_default(obj)
    except Exception:  # noqa: BLE001
        return repr(obj)


class ConfigEntries:
    """Manage the configuration entries.

    An instance of this object is available via `hass.config_entries`.
    """

    def __init__(self, hass: HomeAssistant, hass_config: ConfigType) -> None:
        """Initialize the entry manager."""
        self.hass = hass
        self.flow = ConfigEntriesFlowManager(hass, self, hass_config)
        self.options = OptionsFlowManager(hass)
        self.subentries = ConfigSubentryFlowManager(hass)
        self._hass_config = hass_config
        self._entries = ConfigEntryItems(hass)
        self._store = ConfigEntryStore(hass)
        # Colliding entries which were not loaded, kept in the store until they
        # are backed up and cleaned up after
        self._unloaded_colliding_entries: list[dict[str, Any]] = []
        self._unserializable_entry_ids: set[str] = set()
        self._initialized = asyncio.Event()
        # Optional hook for diverting flows and entry setup (used by sandbox).
        self.router: ConfigEntryRouter | None = None
        EntityRegistryDisabledHandler(hass).async_setup()

    @callback
    def async_domains(
        self, include_ignore: bool = False, include_disabled: bool = False
    ) -> list[str]:
        """Return domains for which we have entries."""
        return list(
            {
                entry.domain: None
                for entry in self._entries.values()
                if (include_ignore or entry.source != SOURCE_IGNORE)
                and (include_disabled or not entry.disabled_by)
            }
        )

    @callback
    def async_get_entry(self, entry_id: str) -> ConfigEntry | None:
        """Return entry with matching entry_id."""
        return self._entries.data.get(entry_id)

    @callback
    def async_get_known_entry(self, entry_id: str) -> ConfigEntry:
        """Return entry with matching entry_id.

        Raises UnknownEntry if entry is not found.
        """
        if (entry := self.async_get_entry(entry_id)) is None:
            raise UnknownEntry(entry_id)
        return entry

    @callback
    def async_entry_ids(self) -> list[str]:
        """Return entry ids."""
        return list(self._entries.data)

    @callback
    def async_has_entries(
        self, domain: str, include_ignore: bool = True, include_disabled: bool = True
    ) -> bool:
        """Return if there are entries for a domain."""
        entries = self._entries.get_entries_for_domain(domain)
        if include_ignore and include_disabled:
            return bool(entries)
        for entry in entries:
            if (include_ignore or entry.source != SOURCE_IGNORE) and (
                include_disabled or not entry.disabled_by
            ):
                return True
        return False

    @callback
    def async_entries(
        self,
        domain: str | None = None,
        include_ignore: bool = True,
        include_disabled: bool = True,
    ) -> list[ConfigEntry]:
        """Return all entries or entries for a specific domain."""
        if domain is None:
            entries: Iterable[ConfigEntry] = self._entries.values()
        else:
            entries = self._entries.get_entries_for_domain(domain)

        if include_ignore and include_disabled:
            return list(entries)

        return [
            entry
            for entry in entries
            if (include_ignore or entry.source != SOURCE_IGNORE)
            and (include_disabled or not entry.disabled_by)
        ]

    @callback
    def async_loaded_entries(self, domain: str) -> list[ConfigEntry]:
        """Return loaded entries for a specific domain.

        This will exclude ignored or disabled config entries.
        """
        entries = self._entries.get_entries_for_domain(domain)

        return [entry for entry in entries if entry.state is ConfigEntryState.LOADED]

    @callback
    def async_entry_for_domain_unique_id(
        self, domain: str, unique_id: str
    ) -> ConfigEntry | None:
        """Return entry for a domain with a matching unique id."""
        return self._entries.get_entry_by_domain_and_unique_id(domain, unique_id)

    async def async_add(self, entry: ConfigEntry) -> None:
        """Add and setup an entry."""
        if entry.entry_id in self._entries.data:
            raise HomeAssistantError(
                f"An entry with the id {entry.entry_id} already exists."
            )

        self._entries[entry.entry_id] = entry
        self.async_update_issues()
        self._async_dispatch(ConfigEntryChange.ADDED, entry)
        # Ignored entries are never set up, so don't load the integration for them
        if entry.source != SOURCE_IGNORE:
            await self.async_setup(entry.entry_id)
        self._async_schedule_save()

    async def async_remove(self, entry_id: str) -> dict[str, Any]:
        """Remove, unload and clean up after an entry."""
        unload_success, entry = await self._async_remove(entry_id)
        self._async_clean_up(entry)

        for discovery_domain in entry.discovery_keys:
            async_dispatcher_send_internal(
                self.hass,
                signal_discovered_config_entry_removed(discovery_domain),
                entry,
            )

        return {"require_restart": not unload_success}

    async def _async_remove(self, entry_id: str) -> tuple[bool, ConfigEntry]:
        """Remove and unload an entry."""
        entry = self.async_get_known_entry(entry_id)

        async with entry.setup_lock:
            if not entry.state.recoverable:
                unload_success = entry.state is not ConfigEntryState.FAILED_UNLOAD
            else:
                unload_success = await self.async_unload(entry_id, _lock=False)

            del self._entries[entry.entry_id]
            await entry.async_remove(self.hass)

            self.async_update_issues()
            self._async_schedule_save()

        return (unload_success, entry)

    @callback
    def _async_clear_registries(self, entry_id: str, domain: str) -> None:
        """Remove devices, entities, issues and restore data of a removed config entry."""
        dr.async_get(self.hass).async_clear_config_entry(entry_id, domain)
        er.async_get(self.hass).async_clear_config_entry(entry_id)
        ir.async_get(self.hass).async_clear_config_entry(entry_id)
        restore_state.async_clear_config_entry(self.hass, entry_id)

    @callback
    def _async_clean_up(self, entry: ConfigEntry) -> None:
        """Clean up after an entry."""
        entry_id = entry.entry_id

        self._async_clear_registries(entry_id, entry.domain)

        # If the configuration entry is removed during reauth, it should
        # abort any reauth flow that is active for the removed entry.
        _abort_reauth_flows(self.hass, entry.domain, entry_id)

        self._async_dispatch(ConfigEntryChange.REMOVED, entry)

    @callback
    def _async_shutdown(self, event: Event) -> None:
        """Call when Home Assistant is stopping."""
        for entry in self._entries.values():
            entry.async_shutdown()
        self.flow.async_shutdown()

    async def async_initialize(self) -> None:
        """Initialize config entry config."""
        config = await self._store.async_load()

        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_shutdown)

        if config is None:
            self._entries = ConfigEntryItems(self.hass)
            self._initialized.set()
            return

        entries: ConfigEntryItems = ConfigEntryItems(self.hass)
        migrated_domains: set[str] = set()
        remove_collisions = (
            not self.hass.config.recovery_mode and not self.hass.config.safe_mode
        )
        stored_entries: dict[str, dict[str, Any]] = {}
        # Removed entry, and its domain after migrating taken over integrations
        removed: list[tuple[dict[str, Any], str]] = []
        for entry in config["entries"]:
            entry_id = entry["entry_id"]
            entry_domain = entry["domain"]
            stored_entries[entry_id] = entry

            # A custom integration that a built-in integration took over keeps its
            # entries, they belong to the built-in domain from now on. Recovery
            # and safe mode change nothing, they are often the way back to an
            # older version that still knows the custom integration.
            if (
                (replacement := loader.MIGRATED_CUSTOM_INTEGRATIONS.get(entry_domain))
                and not self.hass.config.recovery_mode
                and not self.hass.config.safe_mode
            ):
                migrated_domains.add(entry_domain)
                entry_domain = replacement

            if (
                remove_collisions
                and (unique_id := entry["unique_id"]) is not None
                and (
                    existing_entry := entries.get_entry_by_domain_and_unique_id(
                        entry_domain, unique_id
                    )
                )
                is not None
            ):
                if _colliding_entry_rank(entry) < _colliding_entry_rank(
                    stored_entries[existing_entry.entry_id]
                ):
                    removed.append((entry, entry_domain))
                    continue
                del entries[existing_entry.entry_id]
                removed.append((stored_entries[existing_entry.entry_id], entry_domain))

            entries[entry_id] = _config_entry_from_storage(entry, entry_domain)

        self._entries = entries

        if removed:
            removed_entries = [
                (
                    entry,
                    cast(
                        ConfigEntry,
                        entries.get_entry_by_domain_and_unique_id(
                            domain, entry["unique_id"]
                        ),
                    ),
                )
                for entry, domain in removed
            ]
            self._unloaded_colliding_entries = [entry for entry, _ in removed_entries]

            # Remove once started, when the registries have loaded and save
            # without the long startup delay; scripts such as check_config load
            # config entries but never start
            async def _async_remove_collisions(hass: HomeAssistant) -> None:
                await self._async_remove_unique_id_collisions(removed_entries)

            async_at_started(self.hass, _async_remove_collisions)

        if migrated_domains:
            _LOGGER.info(
                "Migrated config entries of %s",
                ", ".join(
                    f"'{domain}' to '{loader.MIGRATED_CUSTOM_INTEGRATIONS[domain]}'"
                    for domain in sorted(migrated_domains)
                ),
            )
            self._async_schedule_save()

        self.async_update_issues()

        if not self.hass.config.recovery_mode and not self.hass.config.safe_mode:
            self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, self._async_scan_orphan_ignored_entries
            )

        self._initialized.set()

    async def async_wait_initialized(self) -> None:
        """Wait until the config entries are loaded from storage."""
        await self._initialized.wait()

    async def _async_scan_orphan_ignored_entries(
        self, event: Event[NoEventData]
    ) -> None:
        """Scan for ignored entries that can be removed.

        Orphaned ignored entries are entries that are in ignored state
        for integrations that are no longer available.
        """
        remove_candidates = [
            entry
            for entry in self.async_entries(
                include_ignore=True,
                include_disabled=False,
            )
            if entry.source == SOURCE_IGNORE
        ]

        if not remove_candidates:
            return

        for entry in remove_candidates:
            try:
                await loader.async_get_integration(self.hass, entry.domain)
            except loader.IntegrationNotFound:
                entry.logger.info(
                    "Integration for ignored config entry %s"
                    " not found. Creating repair issue",
                    entry,
                )
                ir.async_create_issue(
                    self.hass,
                    HOMEASSISTANT_DOMAIN,
                    issue_id=f"orphaned_ignored_entry.{entry.entry_id}",
                    config_entry_id=entry.entry_id,
                    is_fixable=True,
                    is_persistent=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="orphaned_ignored_config_entry",
                    translation_placeholders={"domain": entry.domain},
                    data={
                        "domain": entry.domain,
                        "entry_id": entry.entry_id,
                    },
                )

    async def async_setup(self, entry_id: str, _lock: bool = True) -> bool:
        """Set up a config entry.

        Return True if entry has been successfully loaded.
        """
        entry = self.async_get_known_entry(entry_id)

        if entry.state is not ConfigEntryState.NOT_LOADED:
            raise OperationNotAllowed(
                f"The config entry '{entry.title}' ({entry.domain})"
                f" with entry_id '{entry.entry_id}' cannot be set up"
                f" because it is in state {entry.state}, but needs to"
                f" be in the {ConfigEntryState.NOT_LOADED} state"
            )

        # Remote custom integrations may have no code available on main.
        if entry.sandbox is not None:
            if _lock:
                async with entry.setup_lock:
                    await entry.async_setup(self.hass)
            else:
                await entry.async_setup(self.hass)
            return (
                entry.state is ConfigEntryState.LOADED  # type: ignore[comparison-overlap]
            )

        # Setup Component if not set up yet
        if entry.domain in self.hass.config.components:
            if _lock:
                async with entry.setup_lock:
                    await entry.async_setup(self.hass)
            else:
                await entry.async_setup(self.hass)
        else:
            # Setting up the component will set up all its config entries
            result = await async_setup_component(
                self.hass, entry.domain, self._hass_config
            )

            if not result:
                return result

        return (
            entry.state is ConfigEntryState.LOADED  # type: ignore[comparison-overlap]
        )

    async def async_retry_migration(self, entry_id: str) -> None:
        """Retry migration for a config entry.

        This is only intended for repair flows created to handle
        non-recoverable migration errors.
        """
        entry = self.async_get_known_entry(entry_id)
        if entry.state is not ConfigEntryState.MIGRATION_ERROR:
            raise OperationNotAllowed(
                f"The config entry '{entry.title}' ({entry.domain}) with entry_id"
                f" '{entry.entry_id}' cannot retry the migration as it is not in the"
                f" state {ConfigEntryState.MIGRATION_ERROR} but is in the state {entry.state}"
            )
        if entry.disabled_by:
            raise OperationNotAllowed(
                f"The config entry '{entry.title}' ({entry.domain}) with entry_id"
                f" '{entry.entry_id}' cannot retry the migration as it is disabled by"
                f" {entry.disabled_by}. Please enable the config entry and retry."
            )

        # Config entry was never loaded so we can set state and start setup to try again
        entry._async_set_state(self.hass, ConfigEntryState.NOT_LOADED, None)  # noqa: SLF001
        await self.async_setup(entry_id)

    async def async_unload(self, entry_id: str, _lock: bool = True) -> bool:
        """Unload a config entry."""
        entry = self.async_get_known_entry(entry_id)

        if not entry.state.recoverable:
            raise OperationNotAllowed(
                f"The config entry '{entry.title}' ({entry.domain}) with entry_id"
                f" '{entry.entry_id}' cannot be unloaded because it is in the non"
                f" recoverable state {entry.state}"
            )

        if self.router is not None:
            if (result := await self._async_router_unload(entry, _lock)) is not None:
                return result

        if _lock:
            async with entry.setup_lock:
                return await entry.async_unload(self.hass)

        return await entry.async_unload(self.hass)

    async def _async_router_unload(
        self, entry: ConfigEntry, _lock: bool
    ) -> bool | None:
        """Run the router's remote unload under the entry's setup lock.

        True marks the entry NOT_LOADED; a ConfigEntryError means the
        remote side refused the unload — the entry stays in its current
        state (still loaded remotely) and False is returned. None falls
        through to the default unload path.
        """
        if _lock:
            async with entry.setup_lock:
                return await self._async_router_unload_locked(entry)
        return await self._async_router_unload_locked(entry)

    async def _async_router_unload_locked(self, entry: ConfigEntry) -> bool | None:
        assert self.router is not None
        try:
            result = await self.router.async_unload_entry(entry)
        except ConfigEntryError as err:
            _LOGGER.error(
                "Router failed to unload entry %s (%s): %s",
                entry.title,
                entry.domain,
                err,
            )
            return False
        if result:
            entry.async_cancel_retry_setup()
            entry._async_set_state(  # noqa: SLF001
                self.hass, ConfigEntryState.NOT_LOADED, None
            )
        return result

    @callback
    def async_schedule_reload(self, entry_id: str) -> None:
        """Schedule a config entry to be reloaded."""
        entry = self.async_get_known_entry(entry_id)
        entry.async_cancel_retry_setup()
        self.hass.async_create_task(
            self.async_reload(entry_id),
            f"config entry reload {entry.title} {entry.domain} {entry.entry_id}",
        )

    async def async_reload(self, entry_id: str) -> bool:
        """Reload an entry.

        When reloading from an integration is is preferable to
        call async_schedule_reload instead of this method since
        it will cancel setup retry before starting this method
        in a task which eliminates a race condition where the
        setup retry can fire during the reload.

        If an entry was not loaded, will just load.
        """
        entry = self.async_get_known_entry(entry_id)

        # Cancel the setup retry task before waiting for the
        # reload lock to reduce the chance of concurrent reload
        # attempts.
        entry.async_cancel_retry_setup()

        # Abort any in-progress reauth flow, but keep its issue so a reauth
        # started by the setup below updates it instead of losing its ignore.
        _abort_reauth_flows(self.hass, entry.domain, entry_id)

        try:
            if entry.domain not in self.hass.config.components:
                # If the component is not loaded, just load it as
                # the config entry will be loaded as well. We need
                # to do this before holding the lock to avoid a
                # deadlock.
                await async_setup_component(self.hass, entry.domain, self._hass_config)
                return entry.state is ConfigEntryState.LOADED

            async with entry.setup_lock:
                unload_result = await self.async_unload(entry_id, _lock=False)

                if not unload_result or entry.disabled_by:
                    return unload_result

                return await self.async_setup(entry_id, _lock=False)
        finally:
            entry._async_delete_stale_reauth_issue(self.hass)  # noqa: SLF001

    async def async_set_disabled_by(
        self, entry_id: str, disabled_by: ConfigEntryDisabler | None
    ) -> bool:
        """Disable an entry.

        If disabled_by is changed, the config entry will be reloaded.
        """
        entry = self.async_get_known_entry(entry_id)

        _validate_item(disabled_by=disabled_by)
        if entry.disabled_by is disabled_by:
            return True

        entry.disabled_by = disabled_by
        self._async_schedule_save()
        self._async_dispatch(ConfigEntryChange.UPDATED, entry)

        ir.async_get(self.hass).async_config_entry_disabled_by_changed(entry_id)

        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)

        if not entry.disabled_by:
            # The config entry will no longer be disabled, enable devices and entities
            dr.async_config_entry_disabled_by_changed(dev_reg, entry)
            er.async_config_entry_disabled_by_changed(ent_reg, entry)

        # Load or unload the config entry
        reload_result = await self.async_reload(entry_id)

        if entry.disabled_by:
            # The config entry has been disabled, disable devices and entities
            dr.async_config_entry_disabled_by_changed(dev_reg, entry)
            er.async_config_entry_disabled_by_changed(ent_reg, entry)

        return reload_result

    @callback
    def async_update_entry(
        self,
        entry: ConfigEntry,
        *,
        data: Mapping[str, Any] | Undefined = Undefined,
        discovery_keys: (
            MappingProxyType[str, tuple[DiscoveryKey, ...]] | Undefined
        ) = Undefined,
        minor_version: int | Undefined = Undefined,
        options: Mapping[str, Any] | Undefined = Undefined,
        pref_disable_new_entities: bool | Undefined = Undefined,
        pref_disable_polling: bool | Undefined = Undefined,
        title: str | Undefined = Undefined,
        unique_id: str | Undefined | None = Undefined,
        version: int | Undefined = Undefined,
    ) -> bool:
        """Update a config entry.

        If the entry was changed, the update_listeners are
        fired and this function returns True

        If the entry was not changed, the update_listeners are
        not fired and this function returns False
        """
        return self._async_update_entry(
            entry,
            data=data,
            discovery_keys=discovery_keys,
            minor_version=minor_version,
            options=options,
            pref_disable_new_entities=pref_disable_new_entities,
            pref_disable_polling=pref_disable_polling,
            title=title,
            unique_id=unique_id,
            version=version,
        )

    @callback
    @verify_event_loop_thread("hass.config_entries.async_update_entry")
    def _async_update_entry(
        self,
        entry: ConfigEntry,
        *,
        data: Mapping[str, Any] | Undefined = Undefined,
        discovery_keys: (
            MappingProxyType[str, tuple[DiscoveryKey, ...]] | Undefined
        ) = Undefined,
        minor_version: int | Undefined = Undefined,
        options: Mapping[str, Any] | Undefined = Undefined,
        pref_disable_new_entities: bool | Undefined = Undefined,
        pref_disable_polling: bool | Undefined = Undefined,
        subentries: dict[str, ConfigSubentry] | Undefined = Undefined,
        title: str | Undefined = Undefined,
        unique_id: str | Undefined | None = Undefined,
        version: int | Undefined = Undefined,
    ) -> bool:
        """Update a config entry.

        If the entry was changed, the update_listeners are
        fired and this function returns True

        If the entry was not changed, the update_listeners are
        not fired and this function returns False
        """
        if entry.entry_id not in self._entries:
            raise UnknownEntry(entry.entry_id)

        changed = False
        removed_subentry_ids: set[str] = set()
        _setter = object.__setattr__

        if unique_id is not Undefined and entry.unique_id != unique_id:
            # Deprecated in 2024.11, should fail in 2025.11
            if (
                unique_id is not None
                and self.async_entry_for_domain_unique_id(entry.domain, unique_id)
                is not None
            ):
                report_issue = async_suggest_report_issue(
                    self.hass, integration_domain=entry.domain
                )
                entry.logger.error(
                    (
                        "Unique id of config entry '%s' from integration %s changed to"
                        " '%s' which is already in use, please %s"
                    ),
                    entry.title,
                    entry.domain,
                    unique_id,
                    report_issue,
                )
            # Reindex the entry if the unique_id has changed
            self._entries.update_unique_id(entry, unique_id)
            self.async_update_issues()
            changed = True

        for attr, value in (
            ("discovery_keys", discovery_keys),
            ("minor_version", minor_version),
            ("pref_disable_new_entities", pref_disable_new_entities),
            ("pref_disable_polling", pref_disable_polling),
            ("title", title),
            ("version", version),
        ):
            if value is Undefined or getattr(entry, attr) == value:
                continue

            _setter(entry, attr, value)
            changed = True

        if data is not Undefined and entry.data != data:
            changed = True
            _setter(entry, "data", MappingProxyType(data))

        if options is not Undefined and entry.options != options:
            changed = True
            _setter(entry, "options", MappingProxyType(options))

        if subentries is not Undefined:
            if entry.subentries != subentries:
                removed_subentry_ids = entry.subentries.keys() - subentries.keys()
                changed = True
                _setter(entry, "subentries", MappingProxyType(subentries))

        if not changed:
            return False

        _setter(entry, "modified_at", utcnow())

        if removed_subentry_ids:
            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            issue_reg = ir.async_get(self.hass)
            for subentry_id in removed_subentry_ids:
                dev_reg.async_clear_config_subentry(
                    entry.entry_id, subentry_id, entry.domain
                )
                ent_reg.async_clear_config_subentry(entry.entry_id, subentry_id)
                issue_reg.async_clear_config_subentry(entry.entry_id, subentry_id)

        self._async_save_and_notify(entry)
        return True

    @callback
    def _async_save_and_notify(self, entry: ConfigEntry) -> None:
        for listener in entry.update_listeners:
            self.hass.async_create_task(
                listener(self.hass, entry),
                "config entry update listener"
                f" {entry.title} {entry.domain} {entry.domain}",
            )

        self._async_schedule_save()
        entry.clear_state_cache()
        entry.clear_storage_cache()
        self._async_dispatch(ConfigEntryChange.UPDATED, entry)

    @callback
    def async_add_subentry(self, entry: ConfigEntry, subentry: ConfigSubentry) -> bool:
        """Add a subentry to a config entry."""
        self._raise_if_subentry_unique_id_exists(entry, subentry.unique_id)

        return self._async_update_entry(
            entry,
            subentries=entry.subentries | {subentry.subentry_id: subentry},
        )

    @callback
    def async_remove_subentry(self, entry: ConfigEntry, subentry_id: str) -> bool:
        """Remove a subentry from a config entry."""
        subentries = dict(entry.subentries)
        try:
            subentries.pop(subentry_id)
        except KeyError as err:
            raise UnknownSubEntry from err

        return self._async_update_entry(entry, subentries=subentries)

    @callback
    @verify_event_loop_thread("hass.config_entries.async_update_subentry")
    def async_update_subentry(
        self,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        *,
        data: Mapping[str, Any] | Undefined = Undefined,
        title: str | Undefined = Undefined,
        unique_id: str | Undefined | None = Undefined,
    ) -> bool:
        """Update a config subentry.

        If the subentry was changed, the update_listeners are
        fired and this function returns True

        If the subentry was not changed, the update_listeners are
        not fired and this function returns False
        """
        if entry.entry_id not in self._entries:
            raise UnknownEntry(entry.entry_id)
        if subentry.subentry_id not in entry.subentries:
            raise UnknownSubEntry(subentry.subentry_id)

        changed = False
        _setter = object.__setattr__

        if unique_id is not Undefined and subentry.unique_id != unique_id:
            self._raise_if_subentry_unique_id_exists(entry, unique_id)
            changed = True
            _setter(subentry, "unique_id", unique_id)

        if title is not Undefined and subentry.title != title:
            changed = True
            _setter(subentry, "title", title)

        if data is not Undefined and subentry.data != data:
            changed = True
            _setter(subentry, "data", MappingProxyType(data))

        if not changed:
            return False

        _setter(entry, "modified_at", utcnow())

        self._async_save_and_notify(entry)
        return True

    def _raise_if_subentry_unique_id_exists(
        self, entry: ConfigEntry, unique_id: str | None
    ) -> None:
        """Raise if a subentry with the same unique_id exists."""
        if unique_id is None:
            return
        for existing_subentry in entry.subentries.values():
            if existing_subentry.unique_id == unique_id:
                raise data_entry_flow.AbortFlow("already_configured")

    @callback
    def _async_dispatch(
        self, change_type: ConfigEntryChange, entry: ConfigEntry
    ) -> None:
        """Dispatch a config entry change."""
        async_dispatcher_send_internal(
            self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, change_type, entry
        )

    async def async_forward_entry_setups(
        self, entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> None:
        """Forward the setup of an entry to platforms.

        This method should be awaited before async_setup_entry is finished
        in each integration. This is to ensure that all platforms are loaded
        before the entry is set up. This ensures that the config entry cannot
        be unloaded before all platforms are loaded.
        """
        integration = await loader.async_get_integration(self.hass, entry.domain)
        if not integration.platforms_are_loaded(platforms):
            with async_pause_setup(self.hass, SetupPhases.WAIT_IMPORT_PLATFORMS):
                await integration.async_get_platforms(platforms)

        # A loaded entry's lock is held by another forward, so wait for it
        if not entry.setup_lock.locked() or entry.state is ConfigEntryState.LOADED:
            async with entry.setup_lock:
                if entry.state is not ConfigEntryState.LOADED:
                    raise OperationNotAllowed(
                        f"The config entry '{entry.title}' ({entry.domain}) with "
                        f"entry_id '{entry.entry_id}' cannot forward setup for "
                        f"{platforms} because it is in state {entry.state}, but needs "
                        f"to be in the {ConfigEntryState.LOADED} state"
                    )
                await self._async_forward_entry_setups_locked(entry, platforms)
        else:
            await self._async_forward_entry_setups_locked(entry, platforms)
            # If the lock was held when the forward started, and it was released
            # during the platform setup, it means they did not await the setup call.
            if not entry.setup_lock.locked():
                raise HomeAssistantError(
                    "Detected code that calls async_forward_entry_setups during setup "
                    f"for integration {entry.domain} with title: {entry.title} and "
                    f"entry_id: {entry.entry_id}, without awaiting "
                    "async_forward_entry_setups, which can cause the setup lock to be "
                    "released before the setup is done"
                )

    async def _async_forward_entry_setups_locked(
        self, entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> None:
        await asyncio.gather(
            *(
                create_eager_task(
                    self._async_forward_entry_setup(entry, platform, False),
                    name=(
                        f"config entry forward setup {entry.title} "
                        f"{entry.domain} {entry.entry_id} {platform}"
                    ),
                    loop=self.hass.loop,
                )
                for platform in platforms
            )
        )

    async def _async_forward_entry_setup(
        self,
        entry: ConfigEntry,
        domain: Platform | str,
        preload_platform: bool,
    ) -> bool:
        """Forward the setup of an entry to a different component."""
        # Setup Component if not set up yet
        if domain not in self.hass.config.components:
            with async_pause_setup(self.hass, SetupPhases.WAIT_BASE_PLATFORM_SETUP):
                result = await async_setup_component(
                    self.hass, domain, self._hass_config
                )

            if not result:
                return False

        if preload_platform:
            # If this is a late setup, we need to make sure the platform is loaded
            # so we do not end up waiting for when the EntityComponent calls
            # async_prepare_setup_platform
            integration = await loader.async_get_integration(self.hass, entry.domain)
            if not integration.platforms_are_loaded((domain,)):
                with async_pause_setup(self.hass, SetupPhases.WAIT_IMPORT_PLATFORMS):
                    await integration.async_get_platform(domain)

        integration = loader.async_get_loaded_integration(self.hass, domain)
        await entry.async_setup(self.hass, integration=integration)
        return True

    async def async_unload_platforms(
        self, entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> bool:
        """Forward the unloading of an entry to platforms."""
        return all(
            await asyncio.gather(
                *(
                    create_eager_task(
                        self.async_forward_entry_unload(entry, platform),
                        name=(
                            f"config entry forward unload {entry.title} "
                            f"{entry.domain} {entry.entry_id} {platform}"
                        ),
                        loop=self.hass.loop,
                    )
                    for platform in platforms
                )
            )
        )

    async def async_unload_platforms_or_raise(
        self, entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> None:
        """Forward the unloading of an entry to platforms, raising on failure."""
        if not await self.async_unload_platforms(entry, platforms):
            raise ConfigEntryError(
                translation_domain=HOMEASSISTANT_DOMAIN,
                translation_key="unload_platforms_failed",
            )

    async def async_forward_entry_unload(
        self, entry: ConfigEntry, domain: Platform | str
    ) -> bool:
        """Forward the unloading of an entry to a different component.

        Its is preferred to call async_unload_platforms instead
        of directly calling this method.
        """
        # It was never loaded.
        if domain not in self.hass.config.components:
            return True

        integration = loader.async_get_loaded_integration(self.hass, domain)

        return await entry.async_unload(self.hass, integration=integration)

    async def async_set_sandbox(self, entry: ConfigEntry, group: str) -> None:
        """Assign the entry to a sandbox group and save that right away.

        The sandbox gets its own copy of the integration's stored data, so a lost
        assignment would run the entry here with old data.
        """
        object.__setattr__(entry, "sandbox", group)
        entry.clear_storage_cache()
        await self._store.async_save(self._data_to_save())

    async def _async_remove_unique_id_collisions(
        self, removed_entries: list[tuple[dict[str, Any], ConfigEntry]]
    ) -> None:
        """Back up and remove stored entries which were not loaded.

        The entries have the same domain and unique id as an entry which was
        loaded. They stay in the store until they are backed up and their
        devices, entities and issues are removed.
        """
        timestamp = f"{utcnow():%Y%m%d%H%M%S}"
        path = self.hass.config.path(
            storage.STORAGE_DIR,
            f"{STORAGE_KEY}.unique_id_collisions.{timestamp}.json",
        )
        try:
            await self.hass.async_add_executor_job(
                functools.partial(
                    save_json,
                    path,
                    {"entries": [entry for entry, _ in removed_entries]},
                    private=True,
                    atomic_writes=True,
                )
            )
        except HomeAssistantError as err:
            # The backup is retried on next start
            for entry, kept_entry in removed_entries:
                _LOGGER.error(
                    (
                        "Config entry '%s' (%s) of integration %s was not loaded"
                        " because config entry '%s' (%s) has the same unique id"
                        " '%s'. It could not be backed up to %s and is kept in"
                        " storage: %s"
                    ),
                    entry["title"],
                    entry["entry_id"],
                    kept_entry.domain,
                    kept_entry.title,
                    kept_entry.entry_id,
                    kept_entry.unique_id,
                    path,
                    err,
                )
            return

        for entry, kept_entry in removed_entries:
            removed_entry = _config_entry_from_storage(entry, kept_entry.domain)
            async with removed_entry.setup_lock:
                try:
                    await removed_entry.async_remove(self.hass)
                except Exception:
                    _LOGGER.exception(
                        "Error removing config entry '%s' (%s) of integration %s",
                        entry["title"],
                        entry["entry_id"],
                        kept_entry.domain,
                    )
        for entry, kept_entry in removed_entries:
            self._async_clear_registries(entry["entry_id"], kept_entry.domain)
        ir.async_create_issue(
            self.hass,
            HOMEASSISTANT_DOMAIN,
            f"{ISSUE_UNIQUE_ID_COLLISIONS_REMOVED}_{timestamp}",
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_UNIQUE_ID_COLLISIONS_REMOVED,
            translation_placeholders={
                "backup_path": path,
                "entries": "\n".join(
                    f"- '{entry['title']}' ({kept_entry.domain})"
                    for entry, kept_entry in removed_entries
                ),
            },
        )
        for entry, kept_entry in removed_entries:
            _LOGGER.warning(
                (
                    "Config entry '%s' (%s) of integration %s was removed because"
                    " config entry '%s' (%s) has the same unique id '%s'. It was"
                    " backed up to %s"
                ),
                entry["title"],
                entry["entry_id"],
                kept_entry.domain,
                kept_entry.title,
                kept_entry.entry_id,
                kept_entry.unique_id,
                path,
            )
        self._unloaded_colliding_entries = []
        self._async_schedule_save()

    @callback
    def _async_schedule_save(self) -> None:
        """Save the entity registry to a file."""
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    @callback
    def _data_to_save(self) -> dict[str, list[dict[str, Any]]]:
        """Return data to save."""
        entries: list[dict[str, Any]] = [*self._unloaded_colliding_entries]
        unserializable_entries: list[ConfigEntry] = []
        for entry in self._entries.values():
            try:
                # typing does not know that the storage fragment will serialize to a dict
                entries.append(entry.as_storage_fragment)  # type: ignore[arg-type]
            except TypeError:
                if entry.entry_id not in self._unserializable_entry_ids:
                    self._unserializable_entry_ids.add(entry.entry_id)
                    unserializable_entries.append(entry)

        if unserializable_entries:
            self._async_handle_unserializable_entries(unserializable_entries)

        return {"entries": entries}

    @callback
    def _async_handle_unserializable_entries(self, entries: list[ConfigEntry]) -> None:
        """Log and back up entries which can't be serialized, and remove them."""
        timestamp = f"{utcnow():%Y%m%d%H%M%S%f}"
        path = self.hass.config.path(
            storage.STORAGE_DIR, f"{STORAGE_KEY}.unserializable.{timestamp}.json"
        )
        for entry in entries:
            entry.logger.warning(
                (
                    "Config entry '%s' (%s) of integration %s contains data which"
                    " can't be serialized to JSON: %s. It is not saved, it is backed"
                    " up to %s and will be removed when Home Assistant has started,"
                    " please %s"
                ),
                entry.title,
                entry.entry_id,
                entry.domain,
                self._format_unserializable_data(entry),
                path,
                async_suggest_report_issue(self.hass, integration_domain=entry.domain),
            )
        # The backup doesn't need the registries, so it's written right away
        backup_task = self.hass.async_create_background_task(
            self._async_back_up_unserializable_entries(entries, path),
            "config entries unserializable backup",
        )

        # Remove once started, when the registries have loaded
        async def _async_remove_unserializable(hass: HomeAssistant) -> None:
            await self._async_remove_unserializable_entries(
                entries, timestamp, path, await backup_task
            )

        async_at_started(self.hass, _async_remove_unserializable)

    async def _async_back_up_unserializable_entries(
        self, entries: list[ConfigEntry], path: str
    ) -> bool:
        """Back up entries which can't be serialized, return if successful."""
        try:
            backup = orjson.dumps(
                {"entries": [entry.as_dict() for entry in entries]},
                option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS,
                default=_json_default_repr,
            )
            await self.hass.async_add_executor_job(
                write_utf8_file_atomic, path, backup, True, "wb"
            )
        except (TypeError, HomeAssistantError) as err:
            for entry in entries:
                entry.logger.error(
                    "Config entry '%s' (%s) of integration %s could not be backed up"
                    " to %s: %s",
                    entry.title,
                    entry.entry_id,
                    entry.domain,
                    path,
                    err,
                )
            return False
        return True

    async def _async_remove_unserializable_entries(
        self,
        entries: list[ConfigEntry],
        timestamp: str,
        path: str,
        backed_up: bool,
    ) -> None:
        """Remove entries which can't be serialized."""
        removed: list[ConfigEntry] = []
        for entry in entries:
            # The entry may have been removed in the meantime
            if self._entries.get(entry.entry_id) is not entry:
                self._unserializable_entry_ids.discard(entry.entry_id)
                continue
            # require_restart is intentionally ignored
            await self.async_remove(entry.entry_id)
            # Kept until removed, so saves during the unload don't queue it again
            self._unserializable_entry_ids.discard(entry.entry_id)
            removed.append(entry)
        if not removed or not backed_up:
            return

        ir.async_create_issue(
            self.hass,
            HOMEASSISTANT_DOMAIN,
            f"{ISSUE_UNSERIALIZABLE_ENTRIES_REMOVED}_{timestamp}",
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_UNSERIALIZABLE_ENTRIES_REMOVED,
            translation_placeholders={
                "backup_path": path,
                "entries": "\n".join(
                    f"- '{entry.title}' ({entry.domain})" for entry in removed
                ),
            },
        )

    @staticmethod
    def _format_unserializable_data(entry: ConfigEntry) -> str:
        """Return the paths and types of the data which can't be serialized."""
        # Only paths and types, the data may contain secrets
        return ", ".join(
            f"{path} ({type(value).__name__})"
            for path, value in find_paths_unserializable_data(
                entry.as_dict(), dump=json_dumps_sorted
            ).items()
        )

    async def async_wait_component(self, entry: ConfigEntry) -> bool:
        """Wait for an entry's component to load and return if the entry is loaded.

        This is primarily intended for existing config entries which are loaded at
        startup, awaiting this function will block until the component and all its
        config entries are loaded.
        Config entries which are created after Home Assistant is started can't be waited
        for, the function will just return if the config entry is loaded or not.
        """
        if not await async_wait_component(self.hass, entry.domain):
            return False
        return entry.state is ConfigEntryState.LOADED

    @callback
    def async_update_issues(self) -> None:
        """Update unique id collision issues."""
        with ir.async_refresh_issues(
            self.hass,
            HOMEASSISTANT_DOMAIN,
            issue_id_pattern=f"{ISSUE_UNIQUE_ID_COLLISION}_",
        ):
            for (
                domain,
                unique_ids,
            ) in self._entries._domain_unique_id_index.items():  # noqa: SLF001
                for unique_id, entries in unique_ids.items():
                    # We might mutate the list of entries, so we need a copy to not mess up
                    # the index
                    entries = list(entries)

                    # There's no need to raise an issue for ignored entries, we can
                    # safely remove them once we no longer allow unique id collisions.
                    # Iterate over a copy of the copy to allow mutating while iterating
                    for entry in list(entries):
                        if entry.source == SOURCE_IGNORE:
                            entries.remove(entry)

                    if len(entries) < 2:
                        continue
                    issue_id = f"{ISSUE_UNIQUE_ID_COLLISION}_{domain}_{unique_id}"
                    titles = [f"'{entry.title}'" for entry in entries]
                    translation_placeholders = {
                        "domain": domain,
                        "configure_url": f"/config/integrations/integration/{domain}",
                    }
                    if len(titles) <= UNIQUE_ID_COLLISION_TITLE_LIMIT:
                        translation_key = "config_entry_unique_id_collision"
                        translation_placeholders["titles"] = ", ".join(titles)
                    else:
                        translation_key = "config_entry_unique_id_collision_many"
                        translation_placeholders["number_of_entries"] = str(len(titles))
                        translation_placeholders["titles"] = ", ".join(
                            titles[:UNIQUE_ID_COLLISION_TITLE_LIMIT]
                        )
                        translation_placeholders["title_limit"] = str(
                            UNIQUE_ID_COLLISION_TITLE_LIMIT
                        )

                    ir.async_create_issue(
                        self.hass,
                        HOMEASSISTANT_DOMAIN,
                        issue_id,
                        breaks_in_ha_version="2025.11.0",
                        data={
                            "issue_type": ISSUE_UNIQUE_ID_COLLISION,
                            "unique_id": unique_id,
                        },
                        is_fixable=False,
                        issue_domain=domain,
                        severity=ir.IssueSeverity.ERROR,
                        translation_key=translation_key,
                        translation_placeholders=translation_placeholders,
                    )

                    break  # Only create one issue per domain


def _config_entry_from_storage(entry: dict[str, Any], domain: str) -> ConfigEntry:
    """Create a config entry from a stored entry."""
    return ConfigEntry(
        created_at=datetime.fromisoformat(entry["created_at"]),
        data=entry["data"],
        disabled_by=try_parse_enum(ConfigEntryDisabler, entry["disabled_by"]),
        discovery_keys=MappingProxyType(
            {
                discovery_domain: tuple(
                    DiscoveryKey.from_json_dict(key) for key in keys
                )
                for discovery_domain, keys in entry["discovery_keys"].items()
            }
        ),
        domain=domain,
        entry_id=entry["entry_id"],
        minor_version=entry["minor_version"],
        modified_at=datetime.fromisoformat(entry["modified_at"]),
        options=entry["options"],
        pref_disable_new_entities=entry["pref_disable_new_entities"],
        pref_disable_polling=entry["pref_disable_polling"],
        # Local entries do not persist a placement tag.
        sandbox=entry.get("sandbox"),
        source=entry["source"],
        subentries_data=entry["subentries"],
        title=entry["title"],
        unique_id=entry["unique_id"],
        version=entry["version"],
    )


def _colliding_entry_rank(entry: dict[str, Any]) -> tuple[bool, bool, datetime]:
    """Rank a stored entry, the highest ranked of entries with a colliding unique id is kept."""
    return (
        entry["source"] != SOURCE_IGNORE,
        entry["disabled_by"] is None,
        datetime.fromisoformat(entry["modified_at"]),
    )


@callback
def _async_abort_entries_match(
    other_entries: list[ConfigEntry], match_dict: dict[str, Any] | None = None
) -> None:
    """Abort if current entries match all data.

    Requires `already_configured` in strings.json in user visible flows.
    """
    if match_dict is None:
        if other_entries:
            raise data_entry_flow.AbortFlow("already_configured")  # Match any entry
        return
    for entry in other_entries:
        options_items = entry.options.items()
        data_items = entry.data.items()
        for kv in match_dict.items():
            if kv not in options_items and kv not in data_items:
                break
        else:
            raise data_entry_flow.AbortFlow("already_configured")


class ConfigEntryBaseFlow(
    data_entry_flow.FlowHandler[ConfigFlowContext, ConfigFlowResult]
):
    """Base class for config and option flows."""

    _flow_result = ConfigFlowResult


class ConfigFlow(ConfigEntryBaseFlow):
    """Base class for config flows with some helpers."""

    @override
    def __init_subclass__(cls, *, domain: str | None = None, **kwargs: Any) -> None:
        """Initialize a subclass, register if possible."""
        super().__init_subclass__(**kwargs)
        if domain is not None:
            HANDLERS.register(domain)(cls)

    @property
    def unique_id(self) -> str | None:
        """Return unique ID if available."""
        if not self.context:
            return None

        return self.context.get("unique_id")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler."""
        raise data_entry_flow.UnknownHandler

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Return options flow support for this handler."""
        return cls.async_get_options_flow is not ConfigFlow.async_get_options_flow

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this handler."""
        return {}

    @callback
    def async_update_title_placeholders(
        self, title_placeholders: Mapping[str, str]
    ) -> None:
        """Update title placeholders for the discovery notification.

        Notifies listeners.

        This updates the flow context title_placeholders and notifies listeners
        (such as the frontend) to reload the flow state, updating the discovery
        notification title.

        Only call this method when the flow is not progressing to a new step
        (e.g., from a callback that receives updated data). If the flow is
        progressing to a new step, set title_placeholders directly in context
        before returning the step result, as the step change will trigger
        listener notification automatically.
        """
        # Context is typed as TypedDict but is mutable dict at runtime
        current_placeholders = cast(
            dict[str, str], self.context.setdefault("title_placeholders", {})
        )
        current_placeholders.update(title_placeholders)
        self.async_notify_flow_changed()

    @callback
    def _async_abort_entries_match(
        self, match_dict: dict[str, Any] | None = None
    ) -> None:
        """Abort if current entries match all data.

        Do not abort for the entry that is being updated by the current flow.
        Requires `already_configured` in strings.json in user visible flows.
        """
        _async_abort_entries_match(
            [
                entry
                for entry in self._async_current_entries(include_ignore=False)
                if entry.entry_id != self.context.get("entry_id")
            ],
            match_dict,
        )

    @callback
    def _abort_if_unique_id_mismatch(
        self,
        *,
        reason: str = "unique_id_mismatch",
        description_placeholders: Mapping[str, str] | None = None,
    ) -> None:
        """Abort if the unique ID does not match the reauth/reconfigure context.

        Requires strings.json entry corresponding to the `reason` parameter
        in user visible flows.
        """
        if (
            self.source == SOURCE_REAUTH
            and self._get_reauth_entry().unique_id != self.unique_id
        ) or (
            self.source == SOURCE_RECONFIGURE
            and self._get_reconfigure_entry().unique_id != self.unique_id
        ):
            raise data_entry_flow.AbortFlow(reason, description_placeholders)

    @callback
    def _abort_if_unique_id_configured(
        self,
        updates: dict[str, Any] | None = None,
        reload_on_update: bool = True,
        *,
        error: str = "already_configured",
        description_placeholders: Mapping[str, str] | None = None,
    ) -> None:
        """Abort if the unique ID is already configured.

        Requires strings.json entry corresponding to the `error` parameter
        in user visible flows.
        """
        if self.unique_id is None:
            return

        if not (
            entry := self.hass.config_entries.async_entry_for_domain_unique_id(
                self.handler, self.unique_id
            )
        ):
            return

        should_reload = False
        if (
            updates is not None
            and self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **updates}
            )
            and reload_on_update
            and entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY)
        ):
            # Existing config entry present, and the
            # entry data just changed
            should_reload = True
            if entry.update_listeners:
                report_usage(
                    "has an update listener and should use it for scheduling a reload",
                    core_integration_behavior=ReportBehavior.ERROR,
                    custom_integration_behavior=ReportBehavior.LOG,
                    integration_domain=self.handler,
                )
        elif (
            self.source in DISCOVERY_SOURCES
            and entry.state is ConfigEntryState.SETUP_RETRY
        ):
            # Existing config entry present in retry state, and we
            # just discovered the unique id so we know its online
            should_reload = True
        # Allow ignored entries to be configured on manual user step
        if entry.source == SOURCE_IGNORE and self.source == SOURCE_USER:
            return
        if should_reload:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        raise data_entry_flow.AbortFlow(error, description_placeholders)

    async def async_set_unique_id(
        self, unique_id: str | None = None, *, raise_on_progress: bool = True
    ) -> ConfigEntry | None:
        """Set a unique ID for the config flow.

        Returns optionally existing config entry with same ID.
        """
        if unique_id is None:
            self.context["unique_id"] = None
            return None

        if raise_on_progress:
            if any(
                flow["context"]["source"] != SOURCE_REAUTH
                for flow in self._async_in_progress(
                    include_uninitialized=True, match_context={"unique_id": unique_id}
                )
            ):
                raise data_entry_flow.AbortFlow(
                    "already_in_progress", translation_domain=HOMEASSISTANT_DOMAIN
                )

        self.context["unique_id"] = unique_id

        # Abort discoveries done using the default discovery unique id
        if unique_id != DEFAULT_DISCOVERY_UNIQUE_ID:
            for progress in self._async_in_progress(
                include_uninitialized=True,
                match_context={"unique_id": DEFAULT_DISCOVERY_UNIQUE_ID},
            ):
                self.hass.config_entries.flow.async_abort(progress["flow_id"])

        return self.hass.config_entries.async_entry_for_domain_unique_id(
            self.handler, unique_id
        )

    @callback
    def _set_confirm_only(
        self,
    ) -> None:
        """Deprecated no-op; the confirm only flag it used to set was never read."""
        report_usage(
            "calls _set_confirm_only, which is deprecated and has no effect",
            core_integration_behavior=ReportBehavior.ERROR,
            custom_integration_behavior=ReportBehavior.IGNORE,
            integration_domain=self.handler,
        )

    @callback
    def _async_current_entries(
        self, include_ignore: bool | None = None
    ) -> list[ConfigEntry]:
        """Return current entries.

        If the flow is user initiated, filter out ignored entries,
        unless include_ignore is True.
        """
        return self.hass.config_entries.async_entries(
            self.handler,
            include_ignore or (include_ignore is None and self.source != SOURCE_USER),
        )

    @callback
    def _async_current_ids(self, include_ignore: bool = True) -> set[str | None]:
        """Return current unique IDs."""
        return {
            entry.unique_id
            for entry in self.hass.config_entries.async_entries(
                self.handler, include_ignore=include_ignore
            )
        }

    @callback
    def _async_in_progress(
        self,
        include_uninitialized: bool = False,
        match_context: dict[str, Any] | None = None,
    ) -> list[ConfigFlowResult]:
        """Return other in progress flows for current domain."""
        return [
            flw
            for flw in self.hass.config_entries.flow.async_progress_by_handler(
                self.handler,
                include_uninitialized=include_uninitialized,
                match_context=match_context,
            )
            if flw["flow_id"] != self.flow_id
        ]

    async def async_step_ignore(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Ignore this config flow.

        Ignoring a config flow works by creating a config entry with source set to
        SOURCE_IGNORE.

        There will only be a single active discovery flow per device, also when the
        integration has multiple discovery sources for the same device. This method
        is called when the user ignores a discovered device or service, we then store
        the key for the flow being ignored.

        Once the ignore config entry is created,
        ConfigEntriesFlowManager.async_finish_flow will make sure the
        discovery key is kept up to date since it may not be stable
        unlike the unique id.
        """
        await self.async_set_unique_id(user_input["unique_id"], raise_on_progress=False)
        return self.async_create_entry(title=user_input["title"], data={})

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initiated by the user."""
        return self.async_abort(reason="not_implemented")

    async def _async_handle_discovery_without_unique_id(self) -> None:
        """Mark this flow discovered, without a unique identifier.

        If a flow initiated by discovery, doesn't have a unique ID, this can
        be used alternatively. It will ensure only 1 flow is started and only
        when the handler has no existing config entries.

        It ensures that the discovery can be ignored by the user.

        Requires `already_configured` in strings.json in user visible flows.
        """
        if self.unique_id is not None:
            return

        # Abort if the handler has config entries already
        if self._async_current_entries():
            raise data_entry_flow.AbortFlow("already_configured")

        # Use a special unique id to differentiate
        await self.async_set_unique_id(DEFAULT_DISCOVERY_UNIQUE_ID)
        self._abort_if_unique_id_configured()

        # Abort if any other flow for this handler is already in progress
        if self._async_in_progress(include_uninitialized=True):
            raise data_entry_flow.AbortFlow(
                "already_in_progress", translation_domain=HOMEASSISTANT_DOMAIN
            )

    async def _async_step_discovery_without_unique_id(
        self,
    ) -> ConfigFlowResult:
        """Handle a flow initialized by discovery."""
        await self._async_handle_discovery_without_unique_id()
        return await self.async_step_user()

    async def async_step_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Handle a flow initialized by discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a flow initialized by Bluetooth discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by DHCP discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by HASS IO discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Handle a flow initialized by integration specific discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_homekit(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by Homekit discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_mqtt(
        self, discovery_info: MqttServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by MQTT discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by SSDP discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_usb(self, discovery_info: UsbServiceInfo) -> ConfigFlowResult:
        """Handle a flow initialized by USB discovery."""
        return await self._async_step_discovery_without_unique_id()

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by Zeroconf discovery."""
        return await self._async_step_discovery_without_unique_id()

    def _async_set_next_flow_if_valid(
        self,
        result: ConfigFlowResult,
        next_flow: tuple[FlowType, str] | None,
    ) -> None:
        """Validate and set next_flow in result if provided."""
        if next_flow is None:
            return
        flow_type, flow_id = next_flow
        if flow_type != FlowType.CONFIG_FLOW:
            raise HomeAssistantError(
                "next_flow only supports FlowType.CONFIG_FLOW; "
                "use async_on_create_entry for options or subentry flows"
            )
        # Raises UnknownFlow if the flow does not exist.
        self.hass.config_entries.flow.async_get(flow_id)
        result["next_flow"] = next_flow

    @callback
    @override
    def async_abort(
        self,
        *,
        reason: str,
        description_placeholders: Mapping[str, str] | None = None,
        translation_domain: str | None = None,
        next_flow: tuple[FlowType, str] | None = None,
    ) -> ConfigFlowResult:
        """Abort the config flow."""
        result = super().async_abort(
            reason=reason,
            description_placeholders=description_placeholders,
            translation_domain=translation_domain,
        )
        self._async_set_next_flow_if_valid(result, next_flow)
        return result

    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """Runs after a config flow has created a config entry.

        Can be overridden by integrations to add additional data to the result.
        Example: creating next flow entries to the result which needs a
        config entry created before it can start.
        """
        return result

    @callback
    @override
    def async_create_entry(  # type: ignore[override]
        self,
        *,
        title: str,
        data: Mapping[str, Any],
        description: str | None = None,
        description_placeholders: Mapping[str, str] | None = None,
        next_flow: tuple[FlowType, str] | None = None,
        options: Mapping[str, Any] | None = None,
        subentries: Iterable[ConfigSubentryData] | None = None,
    ) -> ConfigFlowResult:
        """Finish config flow and create a config entry."""
        if self.source in {SOURCE_REAUTH, SOURCE_RECONFIGURE}:
            raise HomeAssistantError(
                f"Creates a new entry in a '{self.source}' flow, "
                "when it is expected to update an existing entry and abort"
            )

        result = super().async_create_entry(
            title=title,
            data=data,
            description=description,
            description_placeholders=description_placeholders,
        )

        result["minor_version"] = self.MINOR_VERSION
        self._async_set_next_flow_if_valid(result, next_flow)
        result["options"] = options or {}
        result["subentries"] = subentries or ()
        result["version"] = self.VERSION

        return result

    @callback
    def __async_update(
        self,
        entry: ConfigEntry,
        *,
        unique_id: str | Undefined | None,
        title: str | Undefined,
        data: Mapping[str, Any] | Undefined,
        data_updates: Mapping[str, Any] | Undefined,
        options: Mapping[str, Any] | Undefined,
    ) -> bool:
        """Update config entry and return result.

        Internal to be used by update_and_abort and
        update_reload_and_abort methods only.
        """

        if data_updates is not Undefined:
            if data is not Undefined:
                raise ValueError("Cannot set both data and data_updates")
            data = entry.data | data_updates
        return self.hass.config_entries.async_update_entry(
            entry=entry,
            unique_id=unique_id,
            title=title,
            data=data,
            options=options,
        )

    @callback
    def async_update_and_abort(
        self,
        entry: ConfigEntry,
        *,
        unique_id: str | Undefined | None = Undefined,
        title: str | Undefined = Undefined,
        data: Mapping[str, Any] | Undefined = Undefined,
        data_updates: Mapping[str, Any] | Undefined = Undefined,
        options: Mapping[str, Any] | Undefined = Undefined,
        reason: str | Undefined = Undefined,
    ) -> ConfigFlowResult:
        """Update config entry and finish config flow.

        Args:
            entry: config entry to update
            unique_id: replace the unique_id of the entry
            title: replace the title of the entry
            data: replace the entry data with new data
            data_updates: add items from data_updates to entry data - existing keys
                are overridden
            options: replace the entry options with new options
            reason: set the reason for the abort, defaults to
                `reauth_successful` or `reconfigure_successful` based on flow source.
                A custom reason requires a matching strings.json entry

        Returns:
            ConfigFlowResult: The result of the config flow.
        """
        self.__async_update(
            entry=entry,
            unique_id=unique_id,
            title=title,
            data=data,
            data_updates=data_updates,
            options=options,
        )
        translation_domain: str | None = None
        if reason is Undefined:
            if self.source == SOURCE_RECONFIGURE:
                reason = "reconfigure_successful"
            else:
                reason = "reauth_successful"
            translation_domain = HOMEASSISTANT_DOMAIN
        return self.async_abort(reason=reason, translation_domain=translation_domain)

    @callback
    def async_update_reload_and_abort(
        self,
        entry: ConfigEntry,
        *,
        unique_id: str | Undefined | None = Undefined,
        title: str | Undefined = Undefined,
        data: Mapping[str, Any] | Undefined = Undefined,
        data_updates: Mapping[str, Any] | Undefined = Undefined,
        options: Mapping[str, Any] | Undefined = Undefined,
        reason: str | Undefined = Undefined,
        reload_even_if_entry_is_unchanged: bool = True,
    ) -> ConfigFlowResult:
        """Update config entry, reload config entry and finish config flow.

        Args:
            entry: config entry to update and reload
            unique_id: replace the unique_id of the entry
            title: replace the title of the entry
            data: replace the entry data with new data
            data_updates: add items from data_updates to entry data - existing keys
                are overridden
            options: replace the entry options with new options
            reason: set the reason for the abort, defaults to
                `reauth_successful` or `reconfigure_successful` based on flow source.
                A custom reason requires a matching strings.json entry
            reload_even_if_entry_is_unchanged: set this to `False` if the entry
                should not be reloaded if it is unchanged

        Returns:
            ConfigFlowResult: The result of the config flow.
        """
        result = self.__async_update(
            entry=entry,
            unique_id=unique_id,
            title=title,
            data=data,
            data_updates=data_updates,
            options=options,
        )
        if reload_even_if_entry_is_unchanged or result:
            if entry.update_listeners:
                report_usage(
                    "has an update listener and should use it for scheduling a reload",
                    core_integration_behavior=ReportBehavior.ERROR,
                    custom_integration_behavior=ReportBehavior.LOG,
                    integration_domain=self.handler,
                )
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        translation_domain: str | None = None
        if reason is Undefined:
            if self.source == SOURCE_RECONFIGURE:
                reason = "reconfigure_successful"
            else:
                reason = "reauth_successful"
            translation_domain = HOMEASSISTANT_DOMAIN
        return self.async_abort(reason=reason, translation_domain=translation_domain)

    @callback
    @override
    def async_show_form(
        self,
        *,
        step_id: str | None = None,
        data_schema: probatio.Schema | None = None,
        errors: dict[str, str] | None = None,
        description_placeholders: Mapping[str, str] | None = None,
        last_step: bool | None = None,
        preview: str | None = None,
    ) -> ConfigFlowResult:
        """Return the definition of a form to gather user input."""
        if self.source == SOURCE_REAUTH and "entry_id" in self.context:
            # If the integration does not provide a name for the reauth title,
            # we append it to the description placeholders.
            # We also need to check entry_id as some integrations bypass the
            # reauth helpers and create a flow without it.
            description_placeholders = dict(description_placeholders or {})
            if description_placeholders.get(CONF_NAME) is None:
                description_placeholders[CONF_NAME] = self._get_reauth_entry().title
        return super().async_show_form(
            step_id=step_id,
            data_schema=data_schema,
            errors=errors,
            description_placeholders=description_placeholders,
            last_step=last_step,
            preview=preview,
        )

    def is_matching(self, other_flow: Self) -> bool:
        """Return True if other_flow is matching this flow."""
        raise NotImplementedError

    @property
    def _reauth_entry_id(self) -> str:
        """Return reauth entry id."""
        if self.source != SOURCE_REAUTH:
            raise ValueError(f"Source is {self.source}, expected {SOURCE_REAUTH}")
        return self.context["entry_id"]

    @callback
    def _get_reauth_entry(self) -> ConfigEntry:
        """Return the reauth config entry linked to the current context."""
        return self.hass.config_entries.async_get_known_entry(self._reauth_entry_id)

    @property
    def _reconfigure_entry_id(self) -> str:
        """Return reconfigure entry id."""
        if self.source != SOURCE_RECONFIGURE:
            raise ValueError(f"Source is {self.source}, expected {SOURCE_RECONFIGURE}")
        return self.context["entry_id"]

    @callback
    def _get_reconfigure_entry(self) -> ConfigEntry:
        """Return the reconfigure config entry linked to the current context."""
        return self.hass.config_entries.async_get_known_entry(
            self._reconfigure_entry_id
        )


class _ConfigSubFlowManager:
    """Mixin class for flow managers which manage flows tied to a config entry."""

    hass: HomeAssistant

    def _async_get_config_entry(self, config_entry_id: str) -> ConfigEntry:
        """Return config entry or raise if not found."""
        return self.hass.config_entries.async_get_known_entry(config_entry_id)


class ConfigSubentryFlowManager(
    data_entry_flow.FlowManager[
        SubentryFlowContext, SubentryFlowResult, tuple[str, str]
    ],
    _ConfigSubFlowManager,
):
    """Manage all the config subentry flows that are in progress."""

    _flow_result = SubentryFlowResult

    @override
    async def async_init(
        self,
        handler: tuple[str, str],
        *,
        context: SubentryFlowContext | None = None,
        data: Any = None,
    ) -> SubentryFlowResult:
        """Start a subentry flow, unless flows must not update the config entry."""
        entry = self._async_get_config_entry(handler[0])
        await _async_load_update_handler(self.hass, entry, {})
        if reason := entry._async_check_flow_update():  # noqa: SLF001
            return SubentryFlowResult(
                type=data_entry_flow.FlowResultType.ABORT,
                flow_id=ulid_util.secure_ulid_now(),
                handler=handler,
                reason=reason,
                translation_domain=HOMEASSISTANT_DOMAIN,
            )
        return await super().async_init(handler, context=context, data=data)

    @override
    async def async_create_flow(
        self,
        handler_key: tuple[str, str],
        *,
        context: FlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> ConfigSubentryFlow:
        """Create a subentry flow for a config entry.

        The entry_id and flow.handler[0] is the same thing to map entry with flow.
        """
        if not context or "source" not in context:
            raise KeyError("Context not set or doesn't have a source set")

        entry_id, subentry_type = handler_key
        entry = self._async_get_config_entry(entry_id)
        if (router := self.hass.config_entries.router) is not None and (
            remote_flow := await router.async_create_subentry_flow(entry, subentry_type)
        ) is not None:
            remote_flow.init_step = context["source"]
            return remote_flow
        handler = await _async_get_flow_handler(self.hass, entry.domain, {})
        subentry_types = handler.async_get_supported_subentry_types(entry)
        if subentry_type not in subentry_types:
            raise data_entry_flow.UnknownHandler(
                f"Config entry '{entry.domain}' does not support"
                f" subentry '{subentry_type}'"
            )
        subentry_flow = subentry_types[subentry_type]()
        subentry_flow.init_step = context["source"]
        return subentry_flow

    @override
    async def async_finish_flow(
        self,
        flow: data_entry_flow.FlowHandler[
            SubentryFlowContext, SubentryFlowResult, tuple[str, str]
        ],
        result: SubentryFlowResult,
    ) -> SubentryFlowResult:
        """Finish a subentry flow and add a new subentry to the configuration entry.

        The flow.handler[0] and entry_id is the same thing to map flow with entry.
        """
        flow = cast(ConfigSubentryFlow, flow)

        if result["type"] is not data_entry_flow.FlowResultType.CREATE_ENTRY:
            return result

        entry_id, subentry_type = flow.handler
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None:
            raise UnknownEntry(entry_id)

        unique_id = result.get("unique_id")
        if unique_id is not None and not isinstance(unique_id, str):
            raise HomeAssistantError("unique_id must be a string")

        self.hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(result["data"]),
                subentry_type=subentry_type,
                title=result["title"],
                unique_id=unique_id,
            ),
        )

        return result


class ConfigSubentryFlow(
    data_entry_flow.FlowHandler[
        SubentryFlowContext, SubentryFlowResult, tuple[str, str]
    ]
):
    """Base class for config subentry flows."""

    _flow_result = SubentryFlowResult
    handler: tuple[str, str]

    @callback
    @override
    def async_create_entry(
        self,
        *,
        title: str | None = None,
        data: Mapping[str, Any],
        description: str | None = None,
        description_placeholders: Mapping[str, str] | None = None,
        unique_id: str | None = None,
    ) -> SubentryFlowResult:
        """Finish config flow and create a config entry."""
        if self.source != SOURCE_USER:
            raise ValueError(f"Source is {self.source}, expected {SOURCE_USER}")

        result = super().async_create_entry(
            title=title,
            data=data,
            description=description,
            description_placeholders=description_placeholders,
        )

        result["unique_id"] = unique_id

        return result

    @callback
    def _async_update(
        self,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        *,
        unique_id: str | Undefined | None = Undefined,
        title: str | Undefined = Undefined,
        data: Mapping[str, Any] | Undefined = Undefined,
        data_updates: Mapping[str, Any] | Undefined = Undefined,
    ) -> bool:
        """Update config subentry and return result.

        Internal to be used by update_and_abort and
        update_reload_and_abort methods only.
        """

        if data_updates is not Undefined:
            if data is not Undefined:
                raise ValueError("Cannot set both data and data_updates")
            data = subentry.data | data_updates
        return self.hass.config_entries.async_update_subentry(
            entry=entry,
            subentry=subentry,
            unique_id=unique_id,
            title=title,
            data=data,
        )

    @callback
    def async_update_and_abort(
        self,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        *,
        unique_id: str | Undefined | None = Undefined,
        title: str | Undefined = Undefined,
        data: Mapping[str, Any] | Undefined = Undefined,
        data_updates: Mapping[str, Any] | Undefined = Undefined,
        reason: str | Undefined = Undefined,
    ) -> SubentryFlowResult:
        """Update config subentry and finish subentry flow.

        :param data: replace the subentry data with new data
        :param data_updates: add items from data_updates to subentry data - existing
        keys are overridden
        :param title: replace the title of the subentry
        :param unique_id: replace the unique_id of the subentry
        :param reason: set the reason for the abort, defaults to
        `reconfigure_successful`. A custom reason requires a matching strings.json entry
        """
        self._async_update(
            entry=entry,
            subentry=subentry,
            unique_id=unique_id,
            title=title,
            data=data,
            data_updates=data_updates,
        )
        translation_domain: str | None = None
        if reason is Undefined:
            reason = "reconfigure_successful"
            translation_domain = HOMEASSISTANT_DOMAIN
        return self.async_abort(reason=reason, translation_domain=translation_domain)

    @callback
    def async_update_reload_and_abort(
        self,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        *,
        unique_id: str | Undefined | None = Undefined,
        title: str | Undefined = Undefined,
        data: Mapping[str, Any] | Undefined = Undefined,
        data_updates: Mapping[str, Any] | Undefined = Undefined,
        reason: str | Undefined = Undefined,
        reload_even_if_entry_is_unchanged: bool = True,
    ) -> SubentryFlowResult:
        """Update config subentry, reload config entry and finish subentry flow.

        :param data: replace the subentry data with new data
        :param data_updates: add items from data_updates to subentry data - existing
        keys are overridden
        :param title: replace the title of the subentry
        :param unique_id: replace the unique_id of the subentry
        :param reason: set the reason for the abort, defaults to
        `reconfigure_successful`. A custom reason requires a matching strings.json entry
        :param reload_even_if_entry_is_unchanged: set this to `False` if the entry
        should not be reloaded if it is unchanged
        """
        result = self._async_update(
            entry=entry,
            subentry=subentry,
            unique_id=unique_id,
            title=title,
            data=data,
            data_updates=data_updates,
        )
        if reload_even_if_entry_is_unchanged or result:
            if entry.update_listeners:
                raise ValueError("Cannot update and reload entry with update listeners")
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        translation_domain: str | None = None
        if reason is Undefined:
            reason = "reconfigure_successful"
            translation_domain = HOMEASSISTANT_DOMAIN
        return self.async_abort(reason=reason, translation_domain=translation_domain)

    @property
    def _entry_id(self) -> str:
        """Return config entry id."""
        return self.handler[0]

    @property
    def _subentry_type(self) -> str:
        """Return type of subentry we are editing/creating."""
        return self.handler[1]

    @callback
    def _get_entry(self) -> ConfigEntry:
        """Return the config entry linked to the current context."""
        return self.hass.config_entries.async_get_known_entry(self._entry_id)

    @property
    def _reconfigure_subentry_id(self) -> str:
        """Return reconfigure subentry id."""
        if self.source != SOURCE_RECONFIGURE:
            raise ValueError(f"Source is {self.source}, expected {SOURCE_RECONFIGURE}")
        return self.context["subentry_id"]

    @callback
    def _get_reconfigure_subentry(self) -> ConfigSubentry:
        """Return the reconfigure config subentry linked to the current context."""
        entry = self.hass.config_entries.async_get_known_entry(self._entry_id)
        subentry_id = self._reconfigure_subentry_id
        if subentry_id not in entry.subentries:
            raise UnknownSubEntry(subentry_id)
        return entry.subentries[subentry_id]


class OptionsFlowManager(
    data_entry_flow.FlowManager[ConfigFlowContext, ConfigFlowResult],
    _ConfigSubFlowManager,
):
    """Manage all the config entry option flows that are in progress."""

    _flow_result = ConfigFlowResult

    @override
    async def async_init(
        self,
        handler: str,
        *,
        context: ConfigFlowContext | None = None,
        data: Any = None,
    ) -> ConfigFlowResult:
        """Start an options flow, unless flows must not update the config entry."""
        entry = self._async_get_config_entry(handler)
        await _async_load_update_handler(self.hass, entry, {})
        if reason := entry._async_check_flow_update():  # noqa: SLF001
            return ConfigFlowResult(
                type=data_entry_flow.FlowResultType.ABORT,
                flow_id=ulid_util.secure_ulid_now(),
                handler=handler,
                reason=reason,
                translation_domain=HOMEASSISTANT_DOMAIN,
            )
        return await super().async_init(handler, context=context, data=data)

    @override
    async def async_create_flow(
        self,
        handler_key: str,
        *,
        context: ConfigFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> OptionsFlow:
        """Create an options flow for a config entry.

        The entry_id and the flow.handler is the same thing to map entry with flow.
        """
        entry = self._async_get_config_entry(handler_key)
        if (router := self.hass.config_entries.router) is not None and (
            remote_flow := await router.async_create_options_flow(entry)
        ) is not None:
            return remote_flow
        handler = await _async_get_flow_handler(self.hass, entry.domain, {})
        return handler.async_get_options_flow(entry)

    @override
    async def async_finish_flow(
        self,
        flow: data_entry_flow.FlowHandler[ConfigFlowContext, ConfigFlowResult],
        result: ConfigFlowResult,
    ) -> ConfigFlowResult:
        """Finish an options flow and update options for configuration entry.

        This method is called when a flow step returns FlowResultType.ABORT or
        FlowResultType.CREATE_ENTRY.

        The flow.handler and the entry_id is the same thing to map flow with entry.
        """
        flow = cast(OptionsFlow, flow)

        if result["type"] is not data_entry_flow.FlowResultType.CREATE_ENTRY:
            return result

        entry = self.hass.config_entries.async_get_known_entry(flow.handler)

        if result["data"] is not None:
            automatic_reload = False
            if isinstance(flow, OptionsFlowWithReload):
                automatic_reload = flow.automatic_reload

            if automatic_reload and entry.update_listeners:
                raise ValueError(
                    "Config entry update listeners should not be"
                    " used with OptionsFlowWithReload"
                )

            if (
                self.hass.config_entries.async_update_entry(
                    entry, options=result["data"]
                )
                and automatic_reload is True
            ):
                self.hass.config_entries.async_schedule_reload(entry.entry_id)

        return result

    @override
    async def _async_setup_preview(
        self, flow: data_entry_flow.FlowHandler[ConfigFlowContext, ConfigFlowResult]
    ) -> None:
        """Set up preview for an option flow handler."""
        entry = self._async_get_config_entry(flow.handler)
        await _load_integration(self.hass, entry.domain, {})
        if entry.domain not in self._preview:
            self._preview.add(entry.domain)
            await flow.async_setup_preview(self.hass)


class OptionsFlow(ConfigEntryBaseFlow):
    """Base class for config options flows."""

    handler: str

    @callback
    def _async_abort_entries_match(
        self, match_dict: dict[str, Any] | None = None
    ) -> None:
        """Abort if another current entry matches all data.

        Requires `already_configured` in strings.json in user visible flows.
        """
        _async_abort_entries_match(
            [
                entry
                for entry in self.hass.config_entries.async_entries(
                    self.config_entry.domain
                )
                if entry is not self.config_entry and entry.source != SOURCE_IGNORE
            ],
            match_dict,
        )

    @property
    def _config_entry_id(self) -> str:
        """Return config entry id.

        Please note that this is not available inside `__init__` method, and
        can only be referenced after initialisation.
        """
        # This is the same as handler, but that's an implementation detail
        if self.handler is None:
            raise ValueError(
                "The config entry id is not available during initialisation"
            )
        return self.handler

    @property
    def config_entry(self) -> ConfigEntry:
        """Return the config entry linked to the current options flow.

        Please note that this is not available inside `__init__` method, and
        can only be referenced after initialisation.
        """
        if self.hass is None:
            raise ValueError("The config entry is not available during initialisation")
        return self.hass.config_entries.async_get_known_entry(self._config_entry_id)


class OptionsFlowWithConfigEntry(OptionsFlow):
    """Base class for options flows with config entry and options.

    This class is being phased out, and should not be referenced in new code.
    It is kept only for backward compatibility, and only for custom integrations.
    """

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry
        self._options = deepcopy(dict(config_entry.options))
        report_usage(
            "inherits from OptionsFlowWithConfigEntry",
            core_behavior=ReportBehavior.ERROR,
            core_integration_behavior=ReportBehavior.ERROR,
            custom_integration_behavior=ReportBehavior.IGNORE,
        )

    @property
    def options(self) -> dict[str, Any]:
        """Return a mutable copy of the config entry options."""
        return self._options


class OptionsFlowWithReload(OptionsFlow):
    """Automatic reloading class for config options flows.

    Triggers an automatic reload of the config entry when the flow ends with
    calling `async_create_entry` with changed options.
    It's not allowed to use this class if the integration uses config entry
    update listeners.
    """

    automatic_reload: bool = True


class EntityRegistryDisabledHandler:
    """Handler when entities related to config entries updated disabled_by."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the handler."""
        self.hass = hass
        self.registry: er.EntityRegistry | None = None
        self.changed: set[str] = set()
        self._remove_call_later: Callable[[], None] | None = None

    @callback
    def async_setup(self) -> None:
        """Set up the disable handler."""
        self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            self._handle_entry_updated,
            event_filter=_handle_entry_updated_filter,
        )

    @callback
    def _handle_entry_updated(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Handle entity registry entry update."""
        if self.registry is None:
            self.registry = er.async_get(self.hass)

        entity_entry = self.registry.async_get(event.data["entity_id"])

        if (
            # Stop if no entry found
            entity_entry is None
            # Stop if entry not connected to config entry
            or entity_entry.config_entry_id is None
            # Stop if the entry got disabled. In that case the entity handles it
            # themselves.
            or entity_entry.disabled_by
        ):
            return

        config_entry = self.hass.config_entries.async_get_known_entry(
            entity_entry.config_entry_id
        )

        if config_entry.entry_id not in self.changed and config_entry.supports_unload:
            self.changed.add(config_entry.entry_id)

        if not self.changed:
            return

        # We are going to delay reloading on *every* entity registry change so that
        # if a user is happily clicking along, it will only reload at the end.

        if self._remove_call_later:
            self._remove_call_later()

        self._remove_call_later = async_call_later(
            self.hass,
            RELOAD_AFTER_UPDATE_DELAY,
            HassJob(self._async_handle_reload, cancel_on_shutdown=True),
        )

    @callback
    def _async_handle_reload(self, _now: Any) -> None:
        """Handle a reload."""
        self._remove_call_later = None
        # An entry may have been removed since the reload was scheduled. Scheduling a
        # reload for it raises UnknownEntry, which would leave the rest of the batch
        # unreloaded with nothing to retry it.
        to_reload = {
            entry_id
            for entry_id in self.changed
            if self.hass.config_entries.async_get_entry(entry_id) is not None
        }
        self.changed = set()

        if not to_reload:
            return

        _LOGGER.info(
            (
                "Reloading configuration entries because disabled_by changed in entity"
                " registry: %s"
            ),
            ", ".join(to_reload),
        )
        for entry_id in to_reload:
            self.hass.config_entries.async_schedule_reload(entry_id)


@callback
def _handle_entry_updated_filter(
    event_data: er.EventEntityRegistryUpdatedData,
) -> bool:
    """Handle entity registry entry update filter.

    Only handle changes to "disabled_by".
    If "disabled_by" was CONFIG_ENTRY, reload is not needed.
    """
    return not (
        event_data["action"] != "update"
        or "disabled_by" not in event_data["changes"]
        or event_data["changes"]["disabled_by"] is er.RegistryEntryDisabler.CONFIG_ENTRY
    )


async def support_entry_unload(hass: HomeAssistant, domain: str) -> bool:
    """Test if a domain supports entry unloading."""
    integration = await loader.async_get_integration(hass, domain)
    component = await integration.async_get_component()
    return hasattr(component, "async_unload_entry")


async def support_remove_from_device(hass: HomeAssistant, domain: str) -> bool:
    """Test if a domain supports being removed from a device."""
    integration = await loader.async_get_integration(hass, domain)
    component = await integration.async_get_component()
    return hasattr(component, "async_remove_config_entry_device")


async def _support_single_config_entry_only(hass: HomeAssistant, domain: str) -> bool:
    """Test if a domain supports only a single config entry."""
    integration = await loader.async_get_integration(hass, domain)
    return integration.single_config_entry


async def _load_integration(
    hass: HomeAssistant, domain: str, hass_config: ConfigType
) -> None:
    try:
        integration = await loader.async_get_integration(hass, domain)
    except loader.IntegrationNotFound as err:
        _LOGGER.error("Cannot find integration %s", domain)
        raise data_entry_flow.UnknownHandler from err

    # Make sure requirements and dependencies of component are resolved
    await async_process_deps_reqs(hass, hass_config, integration)
    try:
        await integration.async_get_platform("config_flow")
    except ImportError as err:
        integration.logger.error(
            "Error occurred loading flow for integration %s: %s",
            domain,
            err,
        )
        raise data_entry_flow.UnknownHandler from err


async def _async_load_update_handler(
    hass: HomeAssistant, entry: ConfigEntry, hass_config: ConfigType
) -> None:
    """Load the flow handler whose version flows check before updating an entry."""
    if entry.sandbox is not None or (
        (router := hass.config_entries.router) is not None
        and router.is_remote_domain(entry.domain)
    ):
        # The worker has the handler and repeats the check.
        return
    await _async_get_flow_handler(hass, entry.domain, hass_config)


async def _async_get_flow_handler(
    hass: HomeAssistant, domain: str, hass_config: ConfigType
) -> type[ConfigFlow]:
    """Get a flow handler for specified domain."""

    # First check if there is a handler registered for the domain
    if loader.is_component_module_loaded(hass, f"{domain}.config_flow") and (
        handler := HANDLERS.get(domain)
    ):
        return handler

    await _load_integration(hass, domain, hass_config)

    if handler := HANDLERS.get(domain):
        return handler

    raise data_entry_flow.UnknownHandler


@callback
def _abort_reauth_flows(hass: HomeAssistant, domain: str, entry_id: str) -> None:
    """Abort reauth flows for an entry."""
    flow_manager = hass.config_entries.flow
    for progress_flow in flow_manager.async_progress_by_handler(
        domain, match_context={"entry_id": entry_id, "source": SOURCE_REAUTH}
    ):
        if "flow_id" in progress_flow:
            # The issue is updated or deleted after a reload, and deleted
            # with the config entry on removal
            flow_manager._reauth_issue_kept_flow_ids.add(progress_flow["flow_id"])  # noqa: SLF001
            flow_manager.async_abort(progress_flow["flow_id"])


# These can be removed if no deprecated constants are in this module anymore
__getattr__ = functools.partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = functools.partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
