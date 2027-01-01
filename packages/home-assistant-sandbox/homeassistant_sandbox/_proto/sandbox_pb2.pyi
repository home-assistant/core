from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Frame(_message.Message):
    __slots__ = ("id", "type", "request", "response")
    ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    RESPONSE_FIELD_NUMBER: _ClassVar[int]
    id: int
    type: str
    request: bytes
    response: Response
    def __init__(self, id: _Optional[int] = ..., type: _Optional[str] = ..., request: _Optional[bytes] = ..., response: _Optional[_Union[Response, _Mapping]] = ...) -> None: ...

class Response(_message.Message):
    __slots__ = ("ok", "result", "error")
    OK_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    result: bytes
    error: Error
    def __init__(self, ok: bool = ..., result: _Optional[bytes] = ..., error: _Optional[_Union[Error, _Mapping]] = ...) -> None: ...

class Error(_message.Message):
    __slots__ = ("message", "type", "invalid", "multiple")
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    INVALID_FIELD_NUMBER: _ClassVar[int]
    MULTIPLE_FIELD_NUMBER: _ClassVar[int]
    message: str
    type: str
    invalid: _containers.RepeatedCompositeFieldContainer[InvalidError]
    multiple: bool
    def __init__(self, message: _Optional[str] = ..., type: _Optional[str] = ..., invalid: _Optional[_Iterable[_Union[InvalidError, _Mapping]]] = ..., multiple: bool = ...) -> None: ...

class InvalidError(_message.Message):
    __slots__ = ("message", "path")
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    PATH_FIELD_NUMBER: _ClassVar[int]
    message: str
    path: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, message: _Optional[str] = ..., path: _Optional[_Iterable[str]] = ...) -> None: ...

class DevicePair(_message.Message):
    __slots__ = ("key", "value")
    KEY_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    key: str
    value: str
    def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...

class DeviceInfo(_message.Message):
    __slots__ = ("identifiers", "connections", "via_device", "entry_type", "name", "manufacturer", "model", "model_id", "sw_version", "hw_version", "serial_number", "suggested_area", "configuration_url", "default_name", "default_manufacturer", "default_model", "translation_key")
    IDENTIFIERS_FIELD_NUMBER: _ClassVar[int]
    CONNECTIONS_FIELD_NUMBER: _ClassVar[int]
    VIA_DEVICE_FIELD_NUMBER: _ClassVar[int]
    ENTRY_TYPE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    MANUFACTURER_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    SW_VERSION_FIELD_NUMBER: _ClassVar[int]
    HW_VERSION_FIELD_NUMBER: _ClassVar[int]
    SERIAL_NUMBER_FIELD_NUMBER: _ClassVar[int]
    SUGGESTED_AREA_FIELD_NUMBER: _ClassVar[int]
    CONFIGURATION_URL_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_NAME_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_MANUFACTURER_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_MODEL_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_KEY_FIELD_NUMBER: _ClassVar[int]
    identifiers: _containers.RepeatedCompositeFieldContainer[DevicePair]
    connections: _containers.RepeatedCompositeFieldContainer[DevicePair]
    via_device: DevicePair
    entry_type: str
    name: str
    manufacturer: str
    model: str
    model_id: str
    sw_version: str
    hw_version: str
    serial_number: str
    suggested_area: str
    configuration_url: str
    default_name: str
    default_manufacturer: str
    default_model: str
    translation_key: str
    def __init__(self, identifiers: _Optional[_Iterable[_Union[DevicePair, _Mapping]]] = ..., connections: _Optional[_Iterable[_Union[DevicePair, _Mapping]]] = ..., via_device: _Optional[_Union[DevicePair, _Mapping]] = ..., entry_type: _Optional[str] = ..., name: _Optional[str] = ..., manufacturer: _Optional[str] = ..., model: _Optional[str] = ..., model_id: _Optional[str] = ..., sw_version: _Optional[str] = ..., hw_version: _Optional[str] = ..., serial_number: _Optional[str] = ..., suggested_area: _Optional[str] = ..., configuration_url: _Optional[str] = ..., default_name: _Optional[str] = ..., default_manufacturer: _Optional[str] = ..., default_model: _Optional[str] = ..., translation_key: _Optional[str] = ...) -> None: ...

class IntegrationSource(_message.Message):
    __slots__ = ("kind", "url", "ref", "tag", "domain", "subdir")
    KIND_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    REF_FIELD_NUMBER: _ClassVar[int]
    TAG_FIELD_NUMBER: _ClassVar[int]
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    SUBDIR_FIELD_NUMBER: _ClassVar[int]
    kind: str
    url: str
    ref: str
    tag: str
    domain: str
    subdir: str
    def __init__(self, kind: _Optional[str] = ..., url: _Optional[str] = ..., ref: _Optional[str] = ..., tag: _Optional[str] = ..., domain: _Optional[str] = ..., subdir: _Optional[str] = ...) -> None: ...

class CoreConfig(_message.Message):
    __slots__ = ("latitude", "longitude", "elevation", "time_zone", "unit_system", "language", "country", "currency", "location_name")
    LATITUDE_FIELD_NUMBER: _ClassVar[int]
    LONGITUDE_FIELD_NUMBER: _ClassVar[int]
    ELEVATION_FIELD_NUMBER: _ClassVar[int]
    TIME_ZONE_FIELD_NUMBER: _ClassVar[int]
    UNIT_SYSTEM_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    COUNTRY_FIELD_NUMBER: _ClassVar[int]
    CURRENCY_FIELD_NUMBER: _ClassVar[int]
    LOCATION_NAME_FIELD_NUMBER: _ClassVar[int]
    latitude: float
    longitude: float
    elevation: float
    time_zone: str
    unit_system: str
    language: str
    country: str
    currency: str
    location_name: str
    def __init__(self, latitude: _Optional[float] = ..., longitude: _Optional[float] = ..., elevation: _Optional[float] = ..., time_zone: _Optional[str] = ..., unit_system: _Optional[str] = ..., language: _Optional[str] = ..., country: _Optional[str] = ..., currency: _Optional[str] = ..., location_name: _Optional[str] = ...) -> None: ...

class EntrySetup(_message.Message):
    __slots__ = ("entry_id", "domain", "title", "data", "options", "source", "unique_id", "version", "minor_version", "integration_source", "core_config", "subentries", "discovery_keys", "pref_disable_new_entities", "pref_disable_polling", "issues", "registry")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    OPTIONS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    UNIQUE_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    MINOR_VERSION_FIELD_NUMBER: _ClassVar[int]
    INTEGRATION_SOURCE_FIELD_NUMBER: _ClassVar[int]
    CORE_CONFIG_FIELD_NUMBER: _ClassVar[int]
    SUBENTRIES_FIELD_NUMBER: _ClassVar[int]
    DISCOVERY_KEYS_FIELD_NUMBER: _ClassVar[int]
    PREF_DISABLE_NEW_ENTITIES_FIELD_NUMBER: _ClassVar[int]
    PREF_DISABLE_POLLING_FIELD_NUMBER: _ClassVar[int]
    ISSUES_FIELD_NUMBER: _ClassVar[int]
    REGISTRY_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    domain: str
    title: str
    data: bytes
    options: bytes
    source: str
    unique_id: str
    version: int
    minor_version: int
    integration_source: IntegrationSource
    core_config: CoreConfig
    subentries: bytes
    discovery_keys: bytes
    pref_disable_new_entities: bool
    pref_disable_polling: bool
    issues: _containers.RepeatedCompositeFieldContainer[Issue]
    registry: RegistryState
    def __init__(self, entry_id: _Optional[str] = ..., domain: _Optional[str] = ..., title: _Optional[str] = ..., data: _Optional[bytes] = ..., options: _Optional[bytes] = ..., source: _Optional[str] = ..., unique_id: _Optional[str] = ..., version: _Optional[int] = ..., minor_version: _Optional[int] = ..., integration_source: _Optional[_Union[IntegrationSource, _Mapping]] = ..., core_config: _Optional[_Union[CoreConfig, _Mapping]] = ..., subentries: _Optional[bytes] = ..., discovery_keys: _Optional[bytes] = ..., pref_disable_new_entities: bool = ..., pref_disable_polling: bool = ..., issues: _Optional[_Iterable[_Union[Issue, _Mapping]]] = ..., registry: _Optional[_Union[RegistryState, _Mapping]] = ...) -> None: ...

class RegistryState(_message.Message):
    __slots__ = ("entities", "disabled_devices")
    class Entity(_message.Message):
        __slots__ = ("domain", "unique_id", "entity_id", "disabled_by")
        DOMAIN_FIELD_NUMBER: _ClassVar[int]
        UNIQUE_ID_FIELD_NUMBER: _ClassVar[int]
        ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
        DISABLED_BY_FIELD_NUMBER: _ClassVar[int]
        domain: str
        unique_id: str
        entity_id: str
        disabled_by: str
        def __init__(self, domain: _Optional[str] = ..., unique_id: _Optional[str] = ..., entity_id: _Optional[str] = ..., disabled_by: _Optional[str] = ...) -> None: ...
    ENTITIES_FIELD_NUMBER: _ClassVar[int]
    DISABLED_DEVICES_FIELD_NUMBER: _ClassVar[int]
    entities: _containers.RepeatedCompositeFieldContainer[RegistryState.Entity]
    disabled_devices: _containers.RepeatedCompositeFieldContainer[DeviceInfo]
    def __init__(self, entities: _Optional[_Iterable[_Union[RegistryState.Entity, _Mapping]]] = ..., disabled_devices: _Optional[_Iterable[_Union[DeviceInfo, _Mapping]]] = ...) -> None: ...

class EntryUpdate(_message.Message):
    __slots__ = ("entry_id", "before", "after")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    BEFORE_FIELD_NUMBER: _ClassVar[int]
    AFTER_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    before: bytes
    after: bytes
    def __init__(self, entry_id: _Optional[str] = ..., before: _Optional[bytes] = ..., after: _Optional[bytes] = ...) -> None: ...

class EntryUpdateResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class EntryCapabilities(_message.Message):
    __slots__ = ("supports_options", "supports_reconfigure", "supports_unload", "supports_remove_device", "subentry_types", "entry_diagnostics", "device_diagnostics", "issue_keys_to_redact")
    SUPPORTS_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    SUPPORTS_RECONFIGURE_FIELD_NUMBER: _ClassVar[int]
    SUPPORTS_UNLOAD_FIELD_NUMBER: _ClassVar[int]
    SUPPORTS_REMOVE_DEVICE_FIELD_NUMBER: _ClassVar[int]
    SUBENTRY_TYPES_FIELD_NUMBER: _ClassVar[int]
    ENTRY_DIAGNOSTICS_FIELD_NUMBER: _ClassVar[int]
    DEVICE_DIAGNOSTICS_FIELD_NUMBER: _ClassVar[int]
    ISSUE_KEYS_TO_REDACT_FIELD_NUMBER: _ClassVar[int]
    supports_options: bool
    supports_reconfigure: bool
    supports_unload: bool
    supports_remove_device: bool
    subentry_types: bytes
    entry_diagnostics: bool
    device_diagnostics: bool
    issue_keys_to_redact: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, supports_options: bool = ..., supports_reconfigure: bool = ..., supports_unload: bool = ..., supports_remove_device: bool = ..., subentry_types: _Optional[bytes] = ..., entry_diagnostics: bool = ..., device_diagnostics: bool = ..., issue_keys_to_redact: _Optional[_Iterable[str]] = ...) -> None: ...

class EntrySetupResult(_message.Message):
    __slots__ = ("ok", "reason", "retry", "retry_after", "translation_domain", "translation_key", "translation_placeholders", "capabilities")
    OK_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    RETRY_FIELD_NUMBER: _ClassVar[int]
    RETRY_AFTER_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_DOMAIN_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_KEY_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_PLACEHOLDERS_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    reason: str
    retry: bool
    retry_after: float
    translation_domain: str
    translation_key: str
    translation_placeholders: bytes
    capabilities: EntryCapabilities
    def __init__(self, ok: bool = ..., reason: _Optional[str] = ..., retry: bool = ..., retry_after: _Optional[float] = ..., translation_domain: _Optional[str] = ..., translation_key: _Optional[str] = ..., translation_placeholders: _Optional[bytes] = ..., capabilities: _Optional[_Union[EntryCapabilities, _Mapping]] = ...) -> None: ...

class EntryUnload(_message.Message):
    __slots__ = ("entry_id",)
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    def __init__(self, entry_id: _Optional[str] = ...) -> None: ...

class EntryUnloadResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...

class EntryRemove(_message.Message):
    __slots__ = ("entry", "siblings")
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    SIBLINGS_FIELD_NUMBER: _ClassVar[int]
    entry: EntrySetup
    siblings: _containers.RepeatedCompositeFieldContainer[EntrySetup]
    def __init__(self, entry: _Optional[_Union[EntrySetup, _Mapping]] = ..., siblings: _Optional[_Iterable[_Union[EntrySetup, _Mapping]]] = ...) -> None: ...

class EntryRemoveResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class Diagnostics(_message.Message):
    __slots__ = ("entry_id", "device")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DEVICE_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    device: DeviceInfo
    def __init__(self, entry_id: _Optional[str] = ..., device: _Optional[_Union[DeviceInfo, _Mapping]] = ...) -> None: ...

class DiagnosticsResult(_message.Message):
    __slots__ = ("data",)
    DATA_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    def __init__(self, data: _Optional[bytes] = ...) -> None: ...

class Issue(_message.Message):
    __slots__ = ("domain", "issue_id", "breaks_in_ha_version", "config_entry_id", "config_subentry_id", "data", "is_persistent", "issue_domain", "learn_more_url", "severity", "translation_key", "translation_placeholders")
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    ISSUE_ID_FIELD_NUMBER: _ClassVar[int]
    BREAKS_IN_HA_VERSION_FIELD_NUMBER: _ClassVar[int]
    CONFIG_ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    CONFIG_SUBENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    IS_PERSISTENT_FIELD_NUMBER: _ClassVar[int]
    ISSUE_DOMAIN_FIELD_NUMBER: _ClassVar[int]
    LEARN_MORE_URL_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_KEY_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_PLACEHOLDERS_FIELD_NUMBER: _ClassVar[int]
    domain: str
    issue_id: str
    breaks_in_ha_version: str
    config_entry_id: str
    config_subentry_id: str
    data: bytes
    is_persistent: bool
    issue_domain: str
    learn_more_url: str
    severity: str
    translation_key: str
    translation_placeholders: bytes
    def __init__(self, domain: _Optional[str] = ..., issue_id: _Optional[str] = ..., breaks_in_ha_version: _Optional[str] = ..., config_entry_id: _Optional[str] = ..., config_subentry_id: _Optional[str] = ..., data: _Optional[bytes] = ..., is_persistent: bool = ..., issue_domain: _Optional[str] = ..., learn_more_url: _Optional[str] = ..., severity: _Optional[str] = ..., translation_key: _Optional[str] = ..., translation_placeholders: _Optional[bytes] = ...) -> None: ...

class IssueUpdate(_message.Message):
    __slots__ = ("issue", "deleted")
    ISSUE_FIELD_NUMBER: _ClassVar[int]
    DELETED_FIELD_NUMBER: _ClassVar[int]
    issue: Issue
    deleted: bool
    def __init__(self, issue: _Optional[_Union[Issue, _Mapping]] = ..., deleted: bool = ...) -> None: ...

class EntityRemove(_message.Message):
    __slots__ = ("sandbox_entity_id",)
    SANDBOX_ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    sandbox_entity_id: str
    def __init__(self, sandbox_entity_id: _Optional[str] = ...) -> None: ...

class EntityRemoveResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class RegistryUpdate(_message.Message):
    __slots__ = ("entry_id", "registry")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    REGISTRY_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    registry: RegistryState
    def __init__(self, entry_id: _Optional[str] = ..., registry: _Optional[_Union[RegistryState, _Mapping]] = ...) -> None: ...

class RegistryUpdateResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class DeviceRemove(_message.Message):
    __slots__ = ("entry_id", "device")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DEVICE_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    device: DeviceInfo
    def __init__(self, entry_id: _Optional[str] = ..., device: _Optional[_Union[DeviceInfo, _Mapping]] = ...) -> None: ...

class DeviceRemoveResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...

class CallService(_message.Message):
    __slots__ = ("domain", "service", "target", "service_data", "context_id", "return_response")
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    SERVICE_DATA_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_ID_FIELD_NUMBER: _ClassVar[int]
    RETURN_RESPONSE_FIELD_NUMBER: _ClassVar[int]
    domain: str
    service: str
    target: bytes
    service_data: bytes
    context_id: str
    return_response: bool
    def __init__(self, domain: _Optional[str] = ..., service: _Optional[str] = ..., target: _Optional[bytes] = ..., service_data: _Optional[bytes] = ..., context_id: _Optional[str] = ..., return_response: bool = ...) -> None: ...

class ServiceResponse(_message.Message):
    __slots__ = ("data",)
    DATA_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    def __init__(self, data: _Optional[bytes] = ...) -> None: ...

class CallServiceResult(_message.Message):
    __slots__ = ("response",)
    RESPONSE_FIELD_NUMBER: _ClassVar[int]
    response: ServiceResponse
    def __init__(self, response: _Optional[_Union[ServiceResponse, _Mapping]] = ...) -> None: ...

class EntityQuery(_message.Message):
    __slots__ = ("sandbox_entity_id", "method", "args", "context_id")
    SANDBOX_ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    METHOD_FIELD_NUMBER: _ClassVar[int]
    ARGS_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_ID_FIELD_NUMBER: _ClassVar[int]
    sandbox_entity_id: str
    method: str
    args: bytes
    context_id: str
    def __init__(self, sandbox_entity_id: _Optional[str] = ..., method: _Optional[str] = ..., args: _Optional[bytes] = ..., context_id: _Optional[str] = ...) -> None: ...

class EntityQueryResult(_message.Message):
    __slots__ = ("result",)
    RESULT_FIELD_NUMBER: _ClassVar[int]
    result: bytes
    def __init__(self, result: _Optional[bytes] = ...) -> None: ...

class GetTranslations(_message.Message):
    __slots__ = ("language", "domains")
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    DOMAINS_FIELD_NUMBER: _ClassVar[int]
    language: str
    domains: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, language: _Optional[str] = ..., domains: _Optional[_Iterable[str]] = ...) -> None: ...

class GetTranslationsResult(_message.Message):
    __slots__ = ("language", "strings")
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    STRINGS_FIELD_NUMBER: _ClassVar[int]
    language: str
    strings: bytes
    def __init__(self, language: _Optional[str] = ..., strings: _Optional[bytes] = ...) -> None: ...

class Shutdown(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ShutdownResult(_message.Message):
    __slots__ = ("ok", "unloaded", "restore_state")
    OK_FIELD_NUMBER: _ClassVar[int]
    UNLOADED_FIELD_NUMBER: _ClassVar[int]
    RESTORE_STATE_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    unloaded: int
    restore_state: bytes
    def __init__(self, ok: bool = ..., unloaded: _Optional[int] = ..., restore_state: _Optional[bytes] = ...) -> None: ...

class Ping(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class PingResult(_message.Message):
    __slots__ = ("pong",)
    PONG_FIELD_NUMBER: _ClassVar[int]
    pong: str
    def __init__(self, pong: _Optional[str] = ...) -> None: ...

class Ready(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class EntryReload(_message.Message):
    __slots__ = ("entry_id",)
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    def __init__(self, entry_id: _Optional[str] = ...) -> None: ...

class EntryReloadResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...

class StartFlow(_message.Message):
    __slots__ = ("domain", "context", "data")
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    domain: str
    context: bytes
    data: bytes
    def __init__(self, domain: _Optional[str] = ..., context: _Optional[bytes] = ..., data: _Optional[bytes] = ...) -> None: ...

class StartFlowResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class FlowInit(_message.Message):
    __slots__ = ("handler", "context", "data", "entry", "subentry_type", "options_flow", "main_flow_id")
    HANDLER_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    SUBENTRY_TYPE_FIELD_NUMBER: _ClassVar[int]
    OPTIONS_FLOW_FIELD_NUMBER: _ClassVar[int]
    MAIN_FLOW_ID_FIELD_NUMBER: _ClassVar[int]
    handler: str
    context: bytes
    data: bytes
    entry: EntrySetup
    subentry_type: str
    options_flow: bool
    main_flow_id: str
    def __init__(self, handler: _Optional[str] = ..., context: _Optional[bytes] = ..., data: _Optional[bytes] = ..., entry: _Optional[_Union[EntrySetup, _Mapping]] = ..., subentry_type: _Optional[str] = ..., options_flow: bool = ..., main_flow_id: _Optional[str] = ...) -> None: ...

class FlowUpdate(_message.Message):
    __slots__ = ("main_flow_id", "result", "progress")
    MAIN_FLOW_ID_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    main_flow_id: str
    result: FlowResult
    progress: float
    def __init__(self, main_flow_id: _Optional[str] = ..., result: _Optional[_Union[FlowResult, _Mapping]] = ..., progress: _Optional[float] = ...) -> None: ...

class FlowStep(_message.Message):
    __slots__ = ("flow_id", "user_input", "entry")
    FLOW_ID_FIELD_NUMBER: _ClassVar[int]
    USER_INPUT_FIELD_NUMBER: _ClassVar[int]
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    flow_id: str
    user_input: bytes
    entry: EntrySetup
    def __init__(self, flow_id: _Optional[str] = ..., user_input: _Optional[bytes] = ..., entry: _Optional[_Union[EntrySetup, _Mapping]] = ...) -> None: ...

class FlowAbort(_message.Message):
    __slots__ = ("flow_id",)
    FLOW_ID_FIELD_NUMBER: _ClassVar[int]
    flow_id: str
    def __init__(self, flow_id: _Optional[str] = ...) -> None: ...

class FlowAbortResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class FlowResult(_message.Message):
    __slots__ = ("type", "flow_id", "handler", "step_id", "reason", "title", "description", "last_step", "version", "minor_version", "data", "options", "errors", "description_placeholders", "context", "data_schema", "has_data_schema", "menu_options", "sort", "subentries", "unique_id", "translation_domain", "automatic_reload", "progress_action", "revision")
    TYPE_FIELD_NUMBER: _ClassVar[int]
    FLOW_ID_FIELD_NUMBER: _ClassVar[int]
    HANDLER_FIELD_NUMBER: _ClassVar[int]
    STEP_ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    LAST_STEP_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    MINOR_VERSION_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    OPTIONS_FIELD_NUMBER: _ClassVar[int]
    ERRORS_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_PLACEHOLDERS_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    DATA_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    HAS_DATA_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    MENU_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    SORT_FIELD_NUMBER: _ClassVar[int]
    SUBENTRIES_FIELD_NUMBER: _ClassVar[int]
    UNIQUE_ID_FIELD_NUMBER: _ClassVar[int]
    TRANSLATION_DOMAIN_FIELD_NUMBER: _ClassVar[int]
    AUTOMATIC_RELOAD_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_ACTION_FIELD_NUMBER: _ClassVar[int]
    REVISION_FIELD_NUMBER: _ClassVar[int]
    type: str
    flow_id: str
    handler: str
    step_id: str
    reason: str
    title: str
    description: str
    last_step: bool
    version: int
    minor_version: int
    data: bytes
    options: bytes
    errors: bytes
    description_placeholders: bytes
    context: bytes
    data_schema: bytes
    has_data_schema: bool
    menu_options: bytes
    sort: bool
    subentries: bytes
    unique_id: str
    translation_domain: str
    automatic_reload: bool
    progress_action: str
    revision: int
    def __init__(self, type: _Optional[str] = ..., flow_id: _Optional[str] = ..., handler: _Optional[str] = ..., step_id: _Optional[str] = ..., reason: _Optional[str] = ..., title: _Optional[str] = ..., description: _Optional[str] = ..., last_step: bool = ..., version: _Optional[int] = ..., minor_version: _Optional[int] = ..., data: _Optional[bytes] = ..., options: _Optional[bytes] = ..., errors: _Optional[bytes] = ..., description_placeholders: _Optional[bytes] = ..., context: _Optional[bytes] = ..., data_schema: _Optional[bytes] = ..., has_data_schema: bool = ..., menu_options: _Optional[bytes] = ..., sort: bool = ..., subentries: _Optional[bytes] = ..., unique_id: _Optional[str] = ..., translation_domain: _Optional[str] = ..., automatic_reload: bool = ..., progress_action: _Optional[str] = ..., revision: _Optional[int] = ...) -> None: ...

class EntityInfo(_message.Message):
    __slots__ = ("description", "device_info")
    class Description(_message.Message):
        __slots__ = ("name", "icon", "entity_category", "device_class", "supported_features", "translation_key")
        NAME_FIELD_NUMBER: _ClassVar[int]
        ICON_FIELD_NUMBER: _ClassVar[int]
        ENTITY_CATEGORY_FIELD_NUMBER: _ClassVar[int]
        DEVICE_CLASS_FIELD_NUMBER: _ClassVar[int]
        SUPPORTED_FEATURES_FIELD_NUMBER: _ClassVar[int]
        TRANSLATION_KEY_FIELD_NUMBER: _ClassVar[int]
        name: str
        icon: str
        entity_category: str
        device_class: str
        supported_features: int
        translation_key: str
        def __init__(self, name: _Optional[str] = ..., icon: _Optional[str] = ..., entity_category: _Optional[str] = ..., device_class: _Optional[str] = ..., supported_features: _Optional[int] = ..., translation_key: _Optional[str] = ...) -> None: ...
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    DEVICE_INFO_FIELD_NUMBER: _ClassVar[int]
    description: EntityInfo.Description
    device_info: DeviceInfo
    def __init__(self, description: _Optional[_Union[EntityInfo.Description, _Mapping]] = ..., device_info: _Optional[_Union[DeviceInfo, _Mapping]] = ...) -> None: ...

class InitialState(_message.Message):
    __slots__ = ("state", "capabilities", "attributes")
    STATE_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_FIELD_NUMBER: _ClassVar[int]
    ATTRIBUTES_FIELD_NUMBER: _ClassVar[int]
    state: str
    capabilities: bytes
    attributes: bytes
    def __init__(self, state: _Optional[str] = ..., capabilities: _Optional[bytes] = ..., attributes: _Optional[bytes] = ...) -> None: ...

class EntityDescription(_message.Message):
    __slots__ = ("entry_id", "domain", "sandbox_entity_id", "unique_id", "has_entity_name", "info", "initial", "config_subentry_id", "disabled_by")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    SANDBOX_ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    UNIQUE_ID_FIELD_NUMBER: _ClassVar[int]
    HAS_ENTITY_NAME_FIELD_NUMBER: _ClassVar[int]
    INFO_FIELD_NUMBER: _ClassVar[int]
    INITIAL_FIELD_NUMBER: _ClassVar[int]
    CONFIG_SUBENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DISABLED_BY_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    domain: str
    sandbox_entity_id: str
    unique_id: str
    has_entity_name: bool
    info: EntityInfo
    initial: InitialState
    config_subentry_id: str
    disabled_by: str
    def __init__(self, entry_id: _Optional[str] = ..., domain: _Optional[str] = ..., sandbox_entity_id: _Optional[str] = ..., unique_id: _Optional[str] = ..., has_entity_name: bool = ..., info: _Optional[_Union[EntityInfo, _Mapping]] = ..., initial: _Optional[_Union[InitialState, _Mapping]] = ..., config_subentry_id: _Optional[str] = ..., disabled_by: _Optional[str] = ...) -> None: ...

class RegisterEntityResult(_message.Message):
    __slots__ = ("entity_id",)
    ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    entity_id: str
    def __init__(self, entity_id: _Optional[str] = ...) -> None: ...

class RegisterDevice(_message.Message):
    __slots__ = ("entry_id", "config_subentry_id", "device", "via")
    ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    CONFIG_SUBENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    DEVICE_FIELD_NUMBER: _ClassVar[int]
    VIA_FIELD_NUMBER: _ClassVar[int]
    entry_id: str
    config_subentry_id: str
    device: DeviceInfo
    via: DeviceInfo
    def __init__(self, entry_id: _Optional[str] = ..., config_subentry_id: _Optional[str] = ..., device: _Optional[_Union[DeviceInfo, _Mapping]] = ..., via: _Optional[_Union[DeviceInfo, _Mapping]] = ...) -> None: ...

class RegisterDeviceResult(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class UnregisterEntity(_message.Message):
    __slots__ = ("sandbox_entity_id",)
    SANDBOX_ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    sandbox_entity_id: str
    def __init__(self, sandbox_entity_id: _Optional[str] = ...) -> None: ...

class UnregisterEntityResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...

class StateChanged(_message.Message):
    __slots__ = ("sandbox_entity_id", "state", "attributes", "context_id")
    SANDBOX_ENTITY_ID_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    ATTRIBUTES_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_ID_FIELD_NUMBER: _ClassVar[int]
    sandbox_entity_id: str
    state: str
    attributes: bytes
    context_id: str
    def __init__(self, sandbox_entity_id: _Optional[str] = ..., state: _Optional[str] = ..., attributes: _Optional[bytes] = ..., context_id: _Optional[str] = ...) -> None: ...

class RegisterService(_message.Message):
    __slots__ = ("domain", "service", "supports_response", "schema")
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    SUPPORTS_RESPONSE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    domain: str
    service: str
    supports_response: str
    schema: bytes
    def __init__(self, domain: _Optional[str] = ..., service: _Optional[str] = ..., supports_response: _Optional[str] = ..., schema: _Optional[bytes] = ...) -> None: ...

class RegisterServiceResult(_message.Message):
    __slots__ = ("ok", "installed")
    OK_FIELD_NUMBER: _ClassVar[int]
    INSTALLED_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    installed: bool
    def __init__(self, ok: bool = ..., installed: bool = ...) -> None: ...

class UnregisterService(_message.Message):
    __slots__ = ("domain", "service")
    DOMAIN_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    domain: str
    service: str
    def __init__(self, domain: _Optional[str] = ..., service: _Optional[str] = ...) -> None: ...

class UnregisterServiceResult(_message.Message):
    __slots__ = ("ok", "removed")
    OK_FIELD_NUMBER: _ClassVar[int]
    REMOVED_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    removed: bool
    def __init__(self, ok: bool = ..., removed: bool = ...) -> None: ...

class FireEvent(_message.Message):
    __slots__ = ("event_type", "event_data", "context_id")
    EVENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    EVENT_DATA_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_ID_FIELD_NUMBER: _ClassVar[int]
    event_type: str
    event_data: bytes
    context_id: str
    def __init__(self, event_type: _Optional[str] = ..., event_data: _Optional[bytes] = ..., context_id: _Optional[str] = ...) -> None: ...

class StoreLoad(_message.Message):
    __slots__ = ("key", "owner")
    class OwnerEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    KEY_FIELD_NUMBER: _ClassVar[int]
    OWNER_FIELD_NUMBER: _ClassVar[int]
    key: str
    owner: _containers.ScalarMap[str, str]
    def __init__(self, key: _Optional[str] = ..., owner: _Optional[_Mapping[str, str]] = ...) -> None: ...

class StoreLoadResult(_message.Message):
    __slots__ = ("data",)
    DATA_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    def __init__(self, data: _Optional[bytes] = ...) -> None: ...

class StoreSave(_message.Message):
    __slots__ = ("key", "data")
    KEY_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    key: str
    data: bytes
    def __init__(self, key: _Optional[str] = ..., data: _Optional[bytes] = ...) -> None: ...

class StoreSaveResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...

class StoreRemove(_message.Message):
    __slots__ = ("key", "owner")
    class OwnerEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    KEY_FIELD_NUMBER: _ClassVar[int]
    OWNER_FIELD_NUMBER: _ClassVar[int]
    key: str
    owner: _containers.ScalarMap[str, str]
    def __init__(self, key: _Optional[str] = ..., owner: _Optional[_Mapping[str, str]] = ...) -> None: ...

class StoreRemoveResult(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: bool = ...) -> None: ...
