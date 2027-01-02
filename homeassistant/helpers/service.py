"""Service calling related helpers."""

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from enum import Enum
from functools import cache, partial
import inspect
import logging
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast, overload

import probatio

from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_ACTION,
    CONF_EXCLUDE,
    CONF_SELECTOR,
    CONF_SERVICE_DATA,
    CONF_SERVICE_DATA_TEMPLATE,
    CONF_SERVICE_TEMPLATE,
    CONF_TARGET,
    ENTITY_MATCH_ALL,
    ENTITY_MATCH_NONE,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Context,
    EntityServiceResponse,
    HassJob,
    HassJobType,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotSupported,
    ServiceValidationError,
    TemplateError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.loader import Integration, async_get_integrations
from homeassistant.util.async_ import create_eager_task
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.yaml import load_yaml_dict
from homeassistant.util.yaml.loader import JSON_TYPE

from . import (
    config_validation as cv,
    device_registry,
    entity_registry,
    selector,
    target as target_helpers,
    template,
)
from .field_visibility import VISIBLE_SCHEMA
from .selector import TargetSelector
from .typing import ConfigType, TemplateVarsType, VolDictType, VolSchemaType

if TYPE_CHECKING:
    from .entity import Entity

CONF_SERVICE_ENTITY_ID = "entity_id"

_LOGGER = logging.getLogger(__name__)

SERVICE_DESCRIPTION_CACHE: HassKey[dict[tuple[str, str], dict[str, Any] | None]] = (
    HassKey("service_description_cache")
)
ALL_SERVICE_DESCRIPTIONS_CACHE: HassKey[
    tuple[set[tuple[str, str]], dict[str, dict[str, Any]]]
] = HassKey("all_service_descriptions_cache")


@cache
def _base_components() -> dict[str, ModuleType]:
    """Return a cached lookup of base components."""
    from homeassistant.components import (  # noqa: PLC0415
        ai_task,
        alarm_control_panel,
        assist_satellite,
        calendar,
        camera,
        climate,
        cover,
        fan,
        humidifier,
        light,
        lock,
        media_player,
        notify,
        remote,
        siren,
        todo,
        update,
        vacuum,
        water_heater,
    )

    return {
        "ai_task": ai_task,
        "alarm_control_panel": alarm_control_panel,
        "assist_satellite": assist_satellite,
        "calendar": calendar,
        "camera": camera,
        "climate": climate,
        "cover": cover,
        "fan": fan,
        "humidifier": humidifier,
        "light": light,
        "lock": lock,
        "media_player": media_player,
        "notify": notify,
        "remote": remote,
        "siren": siren,
        "todo": todo,
        "update": update,
        "vacuum": vacuum,
        "water_heater": water_heater,
    }


def _validate_option_or_feature(option_or_feature: str, label: str) -> Any:
    """Validate attribute option or supported feature."""
    try:
        domain, enum, option = option_or_feature.split(".", 2)
    except ValueError as exc:
        raise probatio.Invalid(
            f"Invalid {label} '{option_or_feature}', expected <domain>.<enum>.<member>"
        ) from exc

    base_components = _base_components()
    if not (base_component := base_components.get(domain)):
        raise probatio.Invalid(f"Unknown base component '{domain}'")

    try:
        attribute_enum = getattr(base_component, enum)
    except AttributeError as exc:
        raise probatio.Invalid(f"Unknown {label} enum '{domain}.{enum}'") from exc

    if not issubclass(attribute_enum, Enum):
        raise probatio.Invalid(f"Expected {label} '{domain}.{enum}' to be an enum")

    try:
        return getattr(attribute_enum, option).value
    except AttributeError as exc:
        raise probatio.Invalid(f"Unknown {label} '{enum}.{option}'") from exc


def validate_attribute_option(attribute_option: str) -> Any:
    """Validate attribute option."""
    return _validate_option_or_feature(attribute_option, "attribute option")


def validate_supported_feature(supported_feature: str) -> Any:
    """Validate supported feature."""
    return _validate_option_or_feature(supported_feature, "supported feature")


# Basic schemas which translate attribute and supported feature enum names
# to their values. Full validation is done by hassfest.services
_FIELD_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_SELECTOR): selector.validate_selector,
        probatio.Optional("filter"): {
            probatio.Optional("attribute"): {
                probatio.Required(str): [probatio.All(str, validate_attribute_option)],
            },
            probatio.Optional("supported_features"): [
                probatio.All(str, validate_supported_feature)
            ],
        },
        probatio.Optional("visible"): VISIBLE_SCHEMA,
    },
    extra=probatio.ALLOW_EXTRA,
)

_SECTION_SCHEMA = probatio.Schema(
    {
        probatio.Optional("visible"): VISIBLE_SCHEMA,
        probatio.Required("fields"): probatio.Schema({str: _FIELD_SCHEMA}),
    },
    extra=probatio.ALLOW_EXTRA,
)


def _validate_field_or_section(value: Any) -> Any:
    """Validate a section if the value has fields, otherwise a field."""
    # An invalid section must not fall back to the field schema, which allows extra keys
    if isinstance(value, dict) and "fields" in value:
        return _SECTION_SCHEMA(value)
    return _FIELD_SCHEMA(value)


_SERVICE_SCHEMA = probatio.Schema(
    {
        probatio.Optional("target"): TargetSelector.CONFIG_SCHEMA,
        probatio.Optional("fields"): probatio.Schema({str: _validate_field_or_section}),
    },
    extra=probatio.ALLOW_EXTRA,
)


def starts_with_dot(key: str) -> str:
    """Check if key starts with dot."""
    if not key.startswith("."):
        raise probatio.Invalid("Key does not start with .")
    return key


_SERVICES_SCHEMA = probatio.Schema(
    {
        probatio.Remove(probatio.All(str, starts_with_dot)): object,
        cv.slug: probatio.Any(None, _SERVICE_SCHEMA),
    }
)


class ServiceParams(TypedDict):
    """Type for service call parameters."""

    domain: str
    service: str
    service_data: dict[str, Any]
    target: dict | None


def call_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    blocking: bool = False,
    variables: TemplateVarsType = None,
    validate_config: bool = True,
) -> None:
    """Call a service based on a config hash."""
    asyncio.run_coroutine_threadsafe(
        async_call_from_config(hass, config, blocking, variables, validate_config),
        hass.loop,
    ).result()


async def async_call_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    blocking: bool = False,
    variables: TemplateVarsType = None,
    validate_config: bool = True,
    context: Context | None = None,
) -> None:
    """Call a service based on a config hash."""
    try:
        params = async_prepare_call_from_config(
            hass, config, variables, validate_config
        )
    except HomeAssistantError as ex:
        if blocking:
            raise
        _LOGGER.error(ex)
    else:
        await hass.services.async_call(**params, blocking=blocking, context=context)


@callback
def async_prepare_call_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    variables: TemplateVarsType = None,
    validate_config: bool = False,
) -> ServiceParams:
    """Prepare to call a service based on a config hash."""
    if validate_config:
        try:
            config = cv.SERVICE_SCHEMA(config)
        except probatio.Invalid as ex:
            raise HomeAssistantError(
                f"Invalid config for calling service: {ex}"
            ) from ex

    if CONF_ACTION in config:
        domain_service = config[CONF_ACTION]
    else:
        domain_service = config[CONF_SERVICE_TEMPLATE]

    if isinstance(domain_service, template.Template):
        try:
            domain_service = domain_service.async_render(variables)
            domain_service = cv.service(domain_service)
        except TemplateError as ex:
            raise HomeAssistantError(
                f"Error rendering service name template: {ex}"
            ) from ex
        except probatio.Invalid as ex:
            raise HomeAssistantError(
                f"Template rendered invalid service: {domain_service}"
            ) from ex

    domain, _, service = domain_service.partition(".")

    target = {}
    if CONF_TARGET in config:
        conf = config[CONF_TARGET]
        try:
            if isinstance(conf, template.Template):
                target.update(conf.async_render(variables))
            else:
                target.update(template.render_complex(conf, variables))

            if TargetKey.ENTITY_ID in target:
                registry = entity_registry.async_get(hass)
                entity_ids = cv.comp_entity_ids_or_uuids(target[TargetKey.ENTITY_ID])
                if entity_ids not in (ENTITY_MATCH_ALL, ENTITY_MATCH_NONE):
                    entity_ids = entity_registry.async_validate_entity_ids(
                        registry, entity_ids
                    )
                target[TargetKey.ENTITY_ID] = entity_ids
        except TemplateError as ex:
            raise HomeAssistantError(
                f"Error rendering service target template: {ex}"
            ) from ex
        except probatio.Invalid as ex:
            raise HomeAssistantError(
                f"Template rendered invalid entity IDs: {target[TargetKey.ENTITY_ID]}"
            ) from ex

        if exclude := target.get(CONF_EXCLUDE):
            try:
                target[CONF_EXCLUDE] = cv.TARGET_EXCLUDE_SCHEMA(exclude)
            except probatio.Invalid as ex:
                raise HomeAssistantError(
                    f"Template rendered invalid exclude block: {exclude}"
                ) from ex

    service_data = {}

    for conf in (CONF_SERVICE_DATA, CONF_SERVICE_DATA_TEMPLATE):
        if conf not in config:
            continue
        try:
            render = template.render_complex(config[conf], variables)
            if not isinstance(render, dict):
                raise HomeAssistantError(
                    translation_domain=HOMEASSISTANT_DOMAIN,
                    translation_key="service_data_template_not_dict",
                )
            service_data.update(render)
        except TemplateError as ex:
            raise HomeAssistantError(
                translation_domain=HOMEASSISTANT_DOMAIN,
                translation_key="service_data_template_error",
                translation_placeholders={"error": str(ex)},
            ) from ex

    if CONF_SERVICE_ENTITY_ID in config:
        if target:
            target[TargetKey.ENTITY_ID] = config[CONF_SERVICE_ENTITY_ID]
        else:
            target = {TargetKey.ENTITY_ID: config[CONF_SERVICE_ENTITY_ID]}

    return {
        "domain": domain,
        "service": service,
        "service_data": service_data,
        "target": target,
    }


def extract_entity_ids(
    service_call: ServiceCall, expand_group: bool = True
) -> set[str]:
    """Extract a list of entity ids from a service call.

    Will convert group entity ids to the entity ids it represents.
    """
    return asyncio.run_coroutine_threadsafe(
        async_extract_entity_ids(service_call, expand_group), service_call.hass.loop
    ).result()


async def async_extract_entities[_EntityT: Entity](
    entities: Iterable[_EntityT],
    service_call: ServiceCall,
    expand_group: bool = True,
) -> list[_EntityT]:
    """Extract a list of entity objects from a service call.

    Will convert group entity ids to the entity ids it represents.
    """
    data_ent_id = service_call.data.get(TargetKey.ENTITY_ID)

    target_selection = target_helpers.TargetSelection(service_call.data)

    if data_ent_id == ENTITY_MATCH_ALL:
        excluded = target_helpers.async_extract_excluded_entity_ids(
            service_call.hass, target_selection, expand_group
        )
        return [
            entity
            for entity in entities
            if entity.available and entity.entity_id not in excluded
        ]

    referenced = target_helpers.async_extract_referenced_entity_ids(
        service_call.hass, target_selection, expand_group
    )
    combined = referenced.referenced | referenced.indirectly_referenced

    found = []

    for entity in entities:
        if entity.entity_id not in combined:
            continue

        combined.remove(entity.entity_id)

        if not entity.available:
            continue

        found.append(entity)

    referenced.log_missing(referenced.referenced & combined, _LOGGER)

    return found


async def async_extract_entity_ids(
    service_call: ServiceCall, expand_group: bool = True
) -> set[str]:
    """Extract a set of entity ids from a service call.

    Will convert group entity ids to the entity ids it represents.
    """
    target_selection = target_helpers.TargetSelection(service_call.data)
    referenced = target_helpers.async_extract_referenced_entity_ids(
        service_call.hass, target_selection, expand_group
    )
    return referenced.referenced | referenced.indirectly_referenced


async def async_extract_config_entry_ids(
    service_call: ServiceCall, expand_group: bool = True
) -> set[str]:
    """Extract referenced config entry ids from a service call."""
    target_selection = target_helpers.TargetSelection(service_call.data)
    referenced = target_helpers.async_extract_referenced_entity_ids(
        service_call.hass, target_selection, expand_group
    )
    ent_reg = entity_registry.async_get(service_call.hass)
    dev_reg = device_registry.async_get(service_call.hass)
    config_entry_ids: set[str] = set()

    # Some devices may have no entities
    for device_id in referenced.referenced_devices:
        if (
            device := dev_reg.async_get(device_id, include_composite_devices=False)
        ) is not None:
            config_entry_ids.add(device.config_entry_id)

    for entity_id in referenced.referenced | referenced.indirectly_referenced:
        entry = ent_reg.async_get(entity_id)
        if entry is not None and entry.config_entry_id is not None:
            config_entry_ids.add(entry.config_entry_id)

    return config_entry_ids


def _load_services_file(integration: Integration) -> JSON_TYPE:
    """Load services file for an integration."""
    try:
        return cast(
            JSON_TYPE,
            _SERVICES_SCHEMA(
                load_yaml_dict(str(integration.file_path / "services.yaml"))
            ),
        )
    except FileNotFoundError:
        _LOGGER.warning(
            "Unable to find services.yaml for the %s integration", integration.domain
        )
        return {}
    except (HomeAssistantError, probatio.Invalid) as ex:
        _LOGGER.warning(
            "Unable to parse services.yaml for the %s integration: %s",
            integration.domain,
            ex,
        )
        return {}


def _load_services_files(integrations: Iterable[Integration]) -> dict[str, JSON_TYPE]:
    """Load service files for multiple integrations."""
    return {
        integration.domain: _load_services_file(integration)
        for integration in integrations
    }


@callback
def async_get_cached_service_description(
    hass: HomeAssistant, domain: str, service: str
) -> dict[str, Any] | None:
    """Return the cached description for a service."""
    return hass.data.get(SERVICE_DESCRIPTION_CACHE, {}).get((domain, service))


async def async_get_all_descriptions(
    hass: HomeAssistant,
) -> dict[str, dict[str, Any]]:
    """Return descriptions (i.e. user documentation) for all service calls."""
    descriptions_cache = hass.data.setdefault(SERVICE_DESCRIPTION_CACHE, {})

    # We don't mutate services here so we avoid calling
    # async_services which makes a copy of every services
    # dict.
    services = hass.services.async_services_internal()

    # See if there are new services not seen before.
    # Any service that we saw before already has an entry in description_cache.
    all_services = {
        (domain, service_name)
        for domain, services_by_domain in services.items()
        for service_name in services_by_domain
    }
    # If we have a complete cache, check if it is still valid
    if all_cache := hass.data.get(ALL_SERVICE_DESCRIPTIONS_CACHE):
        previous_all_services, previous_descriptions_cache = all_cache
        # If the services are the same, we can return the cache
        if previous_all_services == all_services:
            return previous_descriptions_cache

    # Files we loaded for missing descriptions
    loaded: dict[str, JSON_TYPE] = {}
    # We try to avoid making a copy in the event the cache is good,
    # but now we must make a copy in case new services get added
    # while we are loading the missing ones so we do not
    # add the new ones to the cache without their descriptions
    services = {domain: service.copy() for domain, service in services.items()}

    if domains_with_missing_services := {
        domain for domain, _ in all_services.difference(descriptions_cache)
    }:
        ints_or_excs = await async_get_integrations(hass, domains_with_missing_services)
        integrations: list[Integration] = []
        for domain, int_or_exc in ints_or_excs.items():
            if type(int_or_exc) is Integration and int_or_exc.has_services:
                integrations.append(int_or_exc)
                continue
            if TYPE_CHECKING:
                assert isinstance(int_or_exc, Exception)
            _LOGGER.error(
                "Failed to load services.yaml for integration: %s",
                domain,
                exc_info=int_or_exc,
            )

        if integrations:
            loaded = await hass.async_add_executor_job(
                _load_services_files, integrations
            )

    # Build response
    descriptions: dict[str, dict[str, Any]] = {}
    for domain, services_map in services.items():
        descriptions[domain] = {}
        domain_descriptions = descriptions[domain]

        for service_name, service in services_map.items():
            cache_key = (domain, service_name)
            description = descriptions_cache.get(cache_key)
            if description is not None:
                domain_descriptions[service_name] = description
                continue

            # Cache missing descriptions
            domain_yaml = loaded.get(domain) or {}
            # The YAML may be empty for dynamically defined
            # services (e.g. shell_command) that never call
            # service.async_set_service_schema for the dynamic
            # service

            yaml_description = (
                domain_yaml.get(service_name) or {}  # type: ignore[union-attr]
            )

            # Don't warn for missing services, because it triggers false
            # positives for things like scripts, that register as a service
            description = {"fields": yaml_description.get("fields", {})}
            if description_placeholders := service.description_placeholders:
                description["description_placeholders"] = description_placeholders

            for item in ("description", "name", "target"):
                if item in yaml_description:
                    description[item] = yaml_description[item]

            response = service.supports_response
            if response is not SupportsResponse.NONE:
                description["response"] = {
                    "optional": response is SupportsResponse.OPTIONAL,
                }

            descriptions_cache[cache_key] = description

            domain_descriptions[service_name] = description

    hass.data[ALL_SERVICE_DESCRIPTIONS_CACHE] = (all_services, descriptions)
    return descriptions


@callback
def remove_entity_service_fields(call: ServiceCall) -> dict[Any, Any]:
    """Remove entity service fields."""
    return {
        key: val
        for key, val in call.data.items()
        if key not in cv.ENTITY_SERVICE_FIELDS
    }


@callback
def async_set_service_schema(
    hass: HomeAssistant, domain: str, service: str, schema: dict[str, Any]
) -> None:
    """Register a description for a service."""
    domain = domain.lower()
    service = service.lower()

    descriptions_cache = hass.data.setdefault(SERVICE_DESCRIPTION_CACHE, {})

    description = {
        "name": schema.get("name", ""),
        "description": schema.get("description", ""),
        "fields": schema.get("fields", {}),
    }

    if "target" in schema:
        # Match validation applied to descriptions loaded from services.yaml.
        try:
            description["target"] = TargetSelector.CONFIG_SCHEMA(schema["target"])
        except probatio.Invalid as err:
            _LOGGER.warning(
                "Invalid target in the description of service %s.%s, ignoring it: %s",
                domain,
                service,
                err,
            )

    if (
        response := hass.services.supports_response(domain, service)
    ) != SupportsResponse.NONE:
        description["response"] = {
            "optional": response == SupportsResponse.OPTIONAL,
        }

    hass.data.pop(ALL_SERVICE_DESCRIPTIONS_CACHE, None)
    descriptions_cache[(domain, service)] = description


def _get_permissible_entity_candidates(
    call: ServiceCall,
    entities: Mapping[str, Entity],
    entity_perms: Callable[[str, str], bool] | None,
    target_all_entities: bool,
    all_referenced: set[str] | None,
) -> list[Entity]:
    """Get entity candidates that the user is allowed to access."""
    if entity_perms is not None:
        # Check the permissions since entity_perms is set
        if target_all_entities:
            # If we target all entities, we will select all entities the user
            # is allowed to control.
            return [
                entity
                for entity_id, entity in entities.items()
                if entity_perms(entity_id, POLICY_CONTROL)
            ]

        assert all_referenced is not None
        # If they reference specific entities, we will check if they are all
        # allowed to be controlled.
        for entity_id in all_referenced:
            if not entity_perms(entity_id, POLICY_CONTROL):
                raise Unauthorized(
                    context=call.context,
                    entity_id=entity_id,
                    permission=POLICY_CONTROL,
                )

    elif target_all_entities:
        return list(entities.values())

    # We have already validated they have permissions to control all_referenced
    # entities so we do not need to check again.
    if TYPE_CHECKING:
        assert all_referenced is not None
    if (
        len(all_referenced) == 1
        and (single_entity := list(all_referenced)[0])
        and (entity := entities.get(single_entity)) is not None
    ):
        return [entity]

    return [entities[entity_id] for entity_id in all_referenced.intersection(entities)]


@callback
def _raise_for_other_domain_entity(
    hass: HomeAssistant, call: ServiceCall, missing: set[str], entity_domain: str
) -> None:
    """Raise if an explicitly referenced entity belongs to another domain.

    entity_domain is the domain of the entities the action is registered for:
    the action's own domain for an entity component's action, and the domain of
    the platform's entities for an integration's action. An available entity of
    another domain is not missing: the action cannot act on it, and the call
    would otherwise succeed without doing anything. Only entities the call names
    directly are passed in, because a targeted group may mix domains.
    """
    for entity_id in sorted(missing):
        if split_entity_id(entity_id)[0] == entity_domain:
            continue
        state = hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            continue
        raise ServiceNotSupported(call.domain, call.service, entity_id)


async def _resolve_entity_service_call_entities(
    hass: HomeAssistant,
    registered_entities: Mapping[str, Entity] | Callable[[], Mapping[str, Entity]],
    call: ServiceCall,
    required_features: Iterable[int] | None = None,
    entity_device_classes: Iterable[str | None] | None = None,
    admin_only: bool = False,
    entity_domain: str | None = None,
) -> list[Entity] | None:
    """Resolve and filter entities for an entity service call."""
    entity_perms: Callable[[str, str], bool] | None = None

    if call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None:
            raise UnknownUser(context=call.context)
        if not user.is_admin:
            if admin_only:
                raise Unauthorized(context=call.context)
            entity_perms = user.permissions.check_entity

    target_all_entities = call.data.get(TargetKey.ENTITY_ID) == ENTITY_MATCH_ALL

    if target_all_entities:
        referenced: target_helpers.SelectedEntities | None = None
        all_referenced: set[str] | None = None
    else:
        # A set of entities we're trying to target.
        target_selection = target_helpers.TargetSelection(call.data)
        referenced = target_helpers.async_extract_referenced_entity_ids(
            hass, target_selection, True
        )
        all_referenced = referenced.referenced | referenced.indirectly_referenced

    if callable(registered_entities):
        _registered_entities = registered_entities()
    else:
        _registered_entities = registered_entities

    # A list with entities to call the service on.
    entity_candidates = _get_permissible_entity_candidates(
        call,
        _registered_entities,
        entity_perms,
        target_all_entities,
        all_referenced,
    )

    entity_candidates = [e for e in entity_candidates if e.available]

    if target_all_entities and (
        excluded := target_helpers.async_extract_excluded_entity_ids(
            hass, target_helpers.TargetSelection(call.data)
        )
    ):
        entity_candidates = [
            e for e in entity_candidates if e.entity_id not in excluded
        ]

    if not target_all_entities:
        assert referenced is not None
        # Only report on explicit referenced entities
        missing = referenced.referenced.copy()
        for entity in entity_candidates:
            missing.discard(entity.entity_id)
        if missing and entity_domain is not None:
            _raise_for_other_domain_entity(
                hass, call, missing & target_selection.entity_ids, entity_domain
            )
        referenced.log_missing(missing, _LOGGER)

    entities: list[Entity] = []
    for entity in entity_candidates:
        # Skip entities that don't have the required device class.
        if (
            entity_device_classes is not None
            and entity.device_class not in entity_device_classes
        ):
            # If entity explicitly referenced, raise an error
            if referenced is not None and entity.entity_id in referenced.referenced:
                raise ServiceNotSupported(call.domain, call.service, entity.entity_id)

            continue

        # Skip entities that don't have the required feature.
        if required_features is not None and (
            entity.supported_features is None
            or not any(
                entity.supported_features & feature_set == feature_set
                for feature_set in required_features
            )
        ):
            # If entity explicitly referenced, raise an error
            if referenced is not None and entity.entity_id in referenced.referenced:
                raise ServiceNotSupported(call.domain, call.service, entity.entity_id)

            continue

        entities.append(entity)

    if not entities:
        if call.return_response:
            raise HomeAssistantError(
                "Service call requested response data but did not match any entities"
            )
        return None

    return entities


async def _async_handle_entity_calls(
    entity_calls: list[
        tuple[Entity, Callable[[], Coroutine[Any, Any, ServiceResponse]]]
    ],
    *,
    context: Context,
) -> EntityServiceResponse:
    """Handle calls for entities."""

    async def _with_context(
        entity: Entity, target: Callable[[], Coroutine[Any, Any, ServiceResponse]]
    ) -> ServiceResponse:
        entity.async_set_context(context)
        return await target()

    if len(entity_calls) == 1:
        # Single entity case avoids creating task
        entity, target = entity_calls[0]
        single_result = await entity.async_request_call(_with_context(entity, target))
        if entity.should_poll:
            # Context can expire, so set it again before we update
            entity.async_set_context(context)
            await entity.async_update_ha_state(True)
        return {entity.entity_id: single_result}

    entities = [entity for entity, _ in entity_calls]
    results: list[ServiceResponse | BaseException] = await asyncio.gather(
        *[
            entity.async_request_call(_with_context(entity, target))
            for entity, target in entity_calls
        ],
        return_exceptions=True,
    )

    response_data: EntityServiceResponse = {}
    failures: list[tuple[Entity, BaseException]] = []
    for entity, result in zip(entities, results, strict=True):
        if isinstance(result, BaseException):
            failures.append((entity, result))
            continue
        response_data[entity.entity_id] = result

    if failures:
        # Only the first error is raised, and it does not tell which entity failed
        for entity, error in failures:
            if isinstance(error, Exception):
                _LOGGER.warning(
                    "Action failed for %s: %s",
                    entity.entity_id,
                    str(error) or type(error).__name__,
                )
        raise failures[0][1] from None

    tasks: list[asyncio.Task[None]] = []
    for entity in entities:
        if not entity.should_poll:
            continue
        # Context can expire, so set it again before we update
        entity.async_set_context(context)
        tasks.append(create_eager_task(entity.async_update_ha_state(True)))

    if tasks:
        done, pending = await asyncio.wait(tasks)
        assert not pending
        for future in done:
            future.result()

    return response_data


async def async_handle_entity_calls(
    func: str,
    entity_data: Sequence[tuple[Entity, dict[str, Any]]],
    *,
    context: Context,
) -> EntityServiceResponse:
    """Handle calls for multiple entities."""
    return await _async_handle_entity_calls(
        [
            (
                entity,
                partial(getattr(entity, func), **data),
            )
            for entity, data in entity_data
        ],
        context=context,
    )


async def _handle_single_entity_call(
    hass: HomeAssistant,
    entity: Entity,
    func: str | HassJob,
    data: dict | ServiceCall,
) -> ServiceResponse:
    """Handle calling service method."""
    task: asyncio.Future[ServiceResponse] | None
    if isinstance(func, str):
        job = HassJob(
            partial(getattr(entity, func), **data),  # type: ignore[arg-type]
            job_type=entity.get_hassjob_type(func),
        )
        task = hass.async_run_hass_job(job)
    else:
        task = hass.async_run_hass_job(func, entity, data)

    # Guard because callback functions do not return a task when passed to
    # async_run_job.
    result: ServiceResponse = None
    if task is not None:
        result = await task

    if asyncio.iscoroutine(result):
        _LOGGER.error(  # type: ignore[unreachable]
            (
                "Service %s for %s incorrectly returns a coroutine object. Await result"
                " instead in service handler. Report bug to integration author"
            ),
            func,
            entity.entity_id,
        )
        result = await result

    return result


async def entity_service_call(
    hass: HomeAssistant,
    registered_entities: Mapping[str, Entity] | Callable[[], Mapping[str, Entity]],
    func: str | HassJob,
    call: ServiceCall,
    required_features: Iterable[int] | None = None,
    *,
    admin_only: bool = False,
    entity_device_classes: Iterable[str | None] | None = None,
    entity_domain: str | None = None,
) -> EntityServiceResponse | None:
    """Handle an entity service call.

    Calls all platforms simultaneously. entity_domain is the domain of the
    entities the action is registered for.
    """
    entities = await _resolve_entity_service_call_entities(
        hass,
        registered_entities,
        call,
        required_features,
        entity_device_classes,
        admin_only=admin_only,
        entity_domain=entity_domain,
    )
    if entities is None:
        return None

    # If the service function is a string, we'll pass it the service call data
    if isinstance(func, str):
        data: dict | ServiceCall = remove_entity_service_fields(call)
    # If the service function is not a string, we pass the service call
    else:
        data = call

    response_data = await _async_handle_entity_calls(
        [
            (entity, partial(_handle_single_entity_call, hass, entity, func, data))
            for entity in entities
        ],
        context=call.context,
    )

    return response_data if call.return_response else None


async def batched_entity_service_call(
    hass: HomeAssistant,
    registered_entities: Mapping[str, Entity] | Callable[[], Mapping[str, Entity]],
    func: Callable[
        [list[Entity], ServiceCall],
        Coroutine[Any, Any, EntityServiceResponse | None],
    ],
    call: ServiceCall,
    required_features: Iterable[int] | None = None,
    *,
    entity_domain: str | None = None,
) -> EntityServiceResponse | None:
    """Handle a batched entity service call.

    Calls the service function once with all matching entities as a list,
    instead of once per entity. entity_domain is the domain of the entities the
    action is registered for.
    """
    entities = await _resolve_entity_service_call_entities(
        hass,
        registered_entities,
        call,
        required_features,
        entity_domain=entity_domain,
    )
    if entities is None:
        return None

    return_response = call.return_response

    # Create a new ServiceCall without entity service fields.
    call = ServiceCall(
        hass,
        call.domain,
        call.service,
        remove_entity_service_fields(call),
        context=call.context,
        return_response=return_response,
    )
    result = await func(entities, call)

    return result if return_response else None


async def _async_admin_handler(
    hass: HomeAssistant,
    service_job: HassJob[
        [ServiceCall],
        Coroutine[Any, Any, ServiceResponse | EntityServiceResponse]
        | ServiceResponse
        | EntityServiceResponse
        | None,
    ],
    call: ServiceCall,
) -> ServiceResponse | EntityServiceResponse | None:
    """Run an admin service."""
    if call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None:
            raise UnknownUser(context=call.context)
        if not user.is_admin:
            raise Unauthorized(context=call.context)

    task = hass.async_run_hass_job(service_job, call)
    if task is not None:
        return await task
    return None


@callback
def async_register_admin_service(
    hass: HomeAssistant,
    domain: str,
    service: str,
    service_func: Callable[
        [ServiceCall],
        Coroutine[Any, Any, ServiceResponse | EntityServiceResponse]
        | ServiceResponse
        | EntityServiceResponse
        | None,
    ],
    schema: VolSchemaType = probatio.Schema({}, extra=probatio.PREVENT_EXTRA),
    supports_response: SupportsResponse = SupportsResponse.NONE,
    *,
    description_placeholders: Mapping[str, str] | None = None,
) -> None:
    """Register a service that requires admin access."""
    hass.services.async_register(
        domain,
        service,
        partial(
            _async_admin_handler,
            hass,
            HassJob(service_func, f"admin service {domain}.{service}"),
        ),
        schema,
        supports_response,
        description_placeholders=description_placeholders,
    )


@callback
def verify_domain_control(
    domain: str,
) -> Callable[[Callable[[ServiceCall], Any]], Callable[[ServiceCall], Any]]:
    """Ensure permission to access any entity under domain in service call."""

    def decorator(
        service_handler: Callable[[ServiceCall], Any],
    ) -> Callable[[ServiceCall], Any]:
        """Decorate."""
        if not inspect.iscoroutinefunction(service_handler):
            raise HomeAssistantError("Can only decorate async functions.")

        async def check_permissions(call: ServiceCall) -> Any:
            """Check user permission and raise before call if unauthorized."""
            if not call.context.user_id:
                return await service_handler(call)

            hass = call.hass
            user = await hass.auth.async_get_user(call.context.user_id)

            if user is None:
                raise UnknownUser(
                    context=call.context,
                    permission=POLICY_CONTROL,
                    user_id=call.context.user_id,
                )

            reg = entity_registry.async_get(hass)

            authorized = False

            for entity in reg.entities.values():
                if entity.platform != domain:
                    continue

                if user.permissions.check_entity(entity.entity_id, POLICY_CONTROL):
                    authorized = True
                    break

            if not authorized:
                raise Unauthorized(
                    context=call.context,
                    permission=POLICY_CONTROL,
                    user_id=call.context.user_id,
                    perm_category=CAT_ENTITIES,
                )

            return await service_handler(call)

        return check_permissions

    return decorator


class ReloadServiceHelper[_T]:
    """Helper for reload services.

    The helper has the following purposes:
    - Make sure reloads do not happen in parallel
    - Avoid redundant reloads of the same target
    - Keep reloads running if the caller is cancelled
    """

    def __init__(
        self,
        service_func: Callable[[ServiceCall], Coroutine[Any, Any, Any]],
        reload_targets_func: Callable[[ServiceCall], set[_T]],
    ) -> None:
        """Initialize ReloadServiceHelper."""
        self._service_func = service_func
        self._service_running = False
        self._service_condition = asyncio.Condition()
        self._pending_reload_targets: set[_T] = set()
        self._reload_targets_func = reload_targets_func

    async def execute_service(self, service_call: ServiceCall) -> None:
        """Execute the reload independently of caller cancellation."""
        # Reloading may remove and stop the automation that called the service.
        await asyncio.shield(
            service_call.hass.async_create_task(
                self._execute_service(service_call),
                f"reload {service_call.domain}.{service_call.service}",
                eager_start=True,
            )
        )

    async def _execute_service(self, service_call: ServiceCall) -> None:
        """Execute the service.

        If a previous reload task is currently in progress, wait for it to finish first.
        Once the previous reload task has finished, one of the waiting tasks will be
        assigned to execute the reload of the targets it is assigned to reload. The
        other tasks will wait if they should reload the same target, otherwise they
        will wait for the next round.
        """

        do_reload = False
        reload_targets = None
        async with self._service_condition:
            if self._service_running:
                # A previous reload task is already in progress, wait for it to finish,
                # because that task may be reloading a stale version of the resource.
                await self._service_condition.wait()

        while True:
            async with self._service_condition:
                # Once we've passed this point, we assume the version of the resource is
                # the one our task was assigned to reload, or a newer one. Regardless of
                # which, our task is happy as long as the target is reloaded at least
                # once.
                if reload_targets is None:
                    reload_targets = self._reload_targets_func(service_call)
                    self._pending_reload_targets |= reload_targets
                if not self._service_running:
                    # This task will do a reload
                    self._service_running = True
                    do_reload = True
                    break
                # Another task will perform a reload, wait for it to finish
                await self._service_condition.wait()
                # Check if the reload this task is waiting for has been completed
                if reload_targets.isdisjoint(self._pending_reload_targets):
                    break

        if do_reload:
            # Reload, then notify other tasks
            try:
                await self._service_func(service_call)
            finally:
                async with self._service_condition:
                    self._service_running = False
                    self._pending_reload_targets -= reload_targets
                    self._service_condition.notify_all()


def _validate_entity_service_schema(
    schema: VolDictType | VolSchemaType | None, service: str
) -> VolSchemaType:
    """Validate that a schema is an entity service schema."""
    if schema is None or isinstance(schema, dict):
        return cv.make_entity_service_schema(schema)
    if not cv.is_entity_service_schema(schema):
        raise HomeAssistantError(
            f"The {service} service registers an entity service"
            " with a non entity service schema"
        )
    return schema


@callback
def async_register_entity_service(
    hass: HomeAssistant,
    domain: str,
    name: str,
    *,
    admin_only: bool = False,
    description_placeholders: Mapping[str, str] | None = None,
    entity_device_classes: Iterable[str | None] | None = None,
    entity_domain: str | None = None,
    entities: Mapping[str, Entity],
    func: str | Callable[..., Any],
    job_type: HassJobType | None,
    required_features: Iterable[int] | None = None,
    schema: VolDictType | VolSchemaType | None,
    supports_response: SupportsResponse = SupportsResponse.NONE,
) -> None:
    """Help registering an entity service.

    This is called by EntityComponent.async_register_entity_service and
    EntityPlatform.async_register_entity_service and should not be called
    directly by integrations. entity_domain is the domain of the entities the
    action is registered for.
    """
    schema = _validate_entity_service_schema(schema, f"{domain}.{name}")

    service_func: str | HassJob[..., Any]
    service_func = func if isinstance(func, str) else HassJob(func)

    hass.services.async_register(
        domain,
        name,
        partial(
            entity_service_call,
            hass,
            entities,
            service_func,
            admin_only=admin_only,
            entity_device_classes=entity_device_classes,
            entity_domain=entity_domain,
            required_features=required_features,
        ),
        schema,
        supports_response,
        job_type=job_type,
        description_placeholders=description_placeholders,
    )


@callback
def async_register_batched_entity_service[_EntityT: Entity](
    hass: HomeAssistant,
    domain: str,
    name: str,
    *,
    description_placeholders: Mapping[str, str] | None = None,
    entity_domain: str | None = None,
    entities: dict[str, _EntityT],
    func: Callable[
        [list[_EntityT], ServiceCall],
        Coroutine[Any, Any, EntityServiceResponse | None],
    ],
    required_features: Iterable[int] | None = None,
    schema: VolDictType | VolSchemaType | None,
    supports_response: SupportsResponse = SupportsResponse.NONE,
) -> None:
    """Help registering a batched entity service.

    This is called by EntityComponent.async_register_batched_entity_service
    and should not be called directly by integrations. entity_domain is the
    domain of the entities the action is registered for.

    A batched entity service calls the service function once with all
    matching entities as a list, instead of once per entity.
    """
    schema = _validate_entity_service_schema(schema, f"{domain}.{name}")

    hass.services.async_register(
        domain,
        name,
        partial(
            batched_entity_service_call,
            hass,
            entities,
            func,  # type: ignore[arg-type]
            entity_domain=entity_domain,
            required_features=required_features,
        ),
        schema,
        supports_response,
        job_type=HassJobType.Coroutinefunction,
        description_placeholders=description_placeholders,
    )


def _get_platform_entities(
    hass: HomeAssistant,
    entity_domain: str,
    service_domain: str,
) -> dict[str, Entity]:
    """Get platform entities for a service domain."""
    from .entity_platform import DATA_DOMAIN_PLATFORM_ENTITIES  # noqa: PLC0415

    entities = hass.data.get(DATA_DOMAIN_PLATFORM_ENTITIES, {}).get(
        (entity_domain, service_domain)
    )
    if entities is None:
        return {}
    return entities


@callback
def async_register_platform_entity_service(
    hass: HomeAssistant,
    service_domain: str,
    service_name: str,
    *,
    admin_only: bool = False,
    description_placeholders: Mapping[str, str] | None = None,
    entity_device_classes: Iterable[str | None] | None = None,
    entity_domain: str,
    func: str | Callable[..., Any],
    required_features: Iterable[int] | None = None,
    schema: VolDictType | VolSchemaType | None,
    supports_response: SupportsResponse = SupportsResponse.NONE,
) -> None:
    """Help registering a platform entity service."""
    schema = _validate_entity_service_schema(schema, f"{service_domain}.{service_name}")

    service_func: str | HassJob[..., Any]
    service_func = func if isinstance(func, str) else HassJob(func)

    hass.services.async_register(
        service_domain,
        service_name,
        partial(
            entity_service_call,
            hass,
            partial(_get_platform_entities, hass, entity_domain, service_domain),
            service_func,
            admin_only=admin_only,
            entity_device_classes=entity_device_classes,
            entity_domain=entity_domain,
            required_features=required_features,
        ),
        schema,
        supports_response,
        job_type=HassJobType.Coroutinefunction,
        description_placeholders=description_placeholders,
    )


@callback
def async_register_batched_platform_entity_service[_EntityT: Entity](
    hass: HomeAssistant,
    service_domain: str,
    service_name: str,
    *,
    description_placeholders: Mapping[str, str] | None = None,
    entity_domain: str,
    func: Callable[
        [list[_EntityT], ServiceCall],
        Coroutine[Any, Any, EntityServiceResponse | None],
    ],
    required_features: Iterable[int] | None = None,
    schema: VolDictType | VolSchemaType | None,
    supports_response: SupportsResponse = SupportsResponse.NONE,
) -> None:
    """Help registering a batched platform entity service.

    A batched entity service calls the service function once with all
    matching entities as a list, instead of once per entity.
    """
    schema = _validate_entity_service_schema(schema, f"{service_domain}.{service_name}")

    hass.services.async_register(
        service_domain,
        service_name,
        partial(
            batched_entity_service_call,
            hass,
            partial(_get_platform_entities, hass, entity_domain, service_domain),
            func,  # type: ignore[arg-type]
            entity_domain=entity_domain,
            required_features=required_features,
        ),
        schema,
        supports_response,
        job_type=HassJobType.Coroutinefunction,
        description_placeholders=description_placeholders,
    )


@callback
def async_get_config_entry(
    hass: HomeAssistant, domain: str, entry_id: str | None
) -> ConfigEntry:
    """Get and validate a service config entry."""
    if entry_id is None:
        return _async_get_single_loaded_config_entry(hass, domain)
    config_entry = hass.config_entries.async_get_entry(entry_id)
    if not config_entry:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_config_entry_not_found",
            translation_placeholders={
                "domain": domain,
                "entry_id": entry_id,
            },
        )
    if config_entry.domain != domain:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_config_entry_wrong_domain",
            translation_placeholders={
                "domain": domain,
                "entry_title": config_entry.title,
            },
        )
    if config_entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_config_entry_not_loaded",
            translation_placeholders={
                "domain": domain,
                "entry_title": config_entry.title,
            },
        )
    return config_entry


@callback
def _async_get_single_loaded_config_entry(
    hass: HomeAssistant, domain: str
) -> ConfigEntry:
    """Retrieve single loaded config entry.

    This is a fallback for services that do not request (or have not been
    provided with) a config entry ID. Only one config entry should exist
    for the domain, and it must be loaded.
    """
    config_entries = hass.config_entries.async_entries(
        domain, include_ignore=False, include_disabled=False
    )
    if not config_entries:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_found_no_config_entry_for_domain",
            translation_placeholders={"domain": domain},
        )
    if len(config_entries) > 1:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_found_multiple_config_entry_for_domain",
            translation_placeholders={"domain": domain},
        )
    config_entry = config_entries[0]
    if config_entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_config_entry_not_loaded",
            translation_placeholders={
                "domain": domain,
                "entry_title": config_entry.title,
            },
        )
    return config_entry


@overload
def async_get_device_and_config_entry(
    hass: HomeAssistant,
    domain: str,
    device_id: str,
    *,
    include_child_devices: Literal[False],
    include_main_devices: bool = True,
) -> tuple[device_registry.DeviceEntry, ConfigEntry]: ...


@overload
def async_get_device_and_config_entry(
    hass: HomeAssistant,
    domain: str,
    device_id: str,
    *,
    include_child_devices: Literal[True] = True,
    include_main_devices: Literal[False],
) -> tuple[device_registry.ChildDeviceEntry, ConfigEntry]: ...


@overload
def async_get_device_and_config_entry(
    hass: HomeAssistant,
    domain: str,
    device_id: str,
    *,
    include_child_devices: bool = True,
    include_main_devices: bool = True,
) -> tuple[device_registry.AnyDeviceEntry, ConfigEntry]: ...


@callback
def async_get_device_and_config_entry(
    hass: HomeAssistant,
    domain: str,
    device_id: str,
    *,
    include_child_devices: bool = True,
    include_main_devices: bool = True,
) -> tuple[device_registry.AnyDeviceEntry, ConfigEntry]:
    """Get and validate the device and the loaded config entry of the domain owning it.

    Raises ServiceValidationError if the device is unknown, is not owned by a
    config entry of the domain, or if that config entry is not loaded.

    With include_child_devices=False a child-device id raises as an unknown device.
    With include_main_devices=False a main-device id raises as an unknown device;
    as does a composite-device id, because both the splits of a composite and the
    restored composite itself are main devices.
    """
    device, config_entry = device_registry.async_get_device_and_config_entry_for_domain(
        hass,
        device_id,
        domain=domain,
        include_child_devices=include_child_devices,
        include_main_devices=include_main_devices,
    )
    if device is None:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    if config_entry is None:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_device_wrong_domain",
            translation_placeholders={
                "device_name": device.name_by_user or device.name or device_id,
                "domain": domain,
            },
        )
    if config_entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="service_config_entry_not_loaded",
            translation_placeholders={
                "domain": domain,
                "entry_title": config_entry.title,
            },
        )
    return device, config_entry
