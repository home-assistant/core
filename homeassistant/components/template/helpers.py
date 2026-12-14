"""Helpers for template integration."""

import asyncio
from collections.abc import Callable, Coroutine, Mapping
import logging
from typing import Any

import probatio
from probatio.humanize import humanize_error

from homeassistant.components import blueprint
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ACTIONS,
    CONF_CONDITIONS,
    CONF_NAME,
    CONF_STATE,
    CONF_TRIGGERS,
    CONF_UNIQUE_ID,
    CONF_VALUE_TEMPLATE,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers import discovery, template
from homeassistant.helpers.condition import async_validate_conditions_config
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
    async_create_platform_config_not_supported_issue,
    async_get_platforms,
)
from homeassistant.helpers.script import async_validate_actions_config
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.validation_errors import unexpected_validation_error
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_ADDITIONAL_OPTIONS,
    CONF_DEFAULT_ENTITY_ID,
    DOMAIN,
    PLATFORMS,
    TemplateService,
)
from .coordinator import TriggerUpdateCoordinator
from .entity import AbstractTemplateEntity
from .template_entity import TemplateEntity
from .trigger_entity import TriggerEntity

DATA_BLUEPRINTS = "template_blueprints"

DATA_COORDINATORS: HassKey[list[TriggerUpdateCoordinator]] = HassKey(DOMAIN)

_LOGGER = logging.getLogger(__name__)

type CreateTemplateEntitiesCallback = Callable[
    [type[TemplateEntity], AddEntitiesCallback, HomeAssistant, list[dict], str | None],
    None,
]


@callback
def templates_with_blueprint(hass: HomeAssistant, blueprint_path: str) -> list[str]:
    """Return all template entity ids that reference the blueprint."""
    return [
        entity_id
        for platform in async_get_platforms(hass, DOMAIN)
        for entity_id, template_entity in platform.entities.items()
        if isinstance(template_entity, AbstractTemplateEntity)
        and template_entity.referenced_blueprint == blueprint_path
    ]


@callback
def blueprint_in_template(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the blueprint the template entity is based on or None."""
    for platform in async_get_platforms(hass, DOMAIN):
        if isinstance(
            (template_entity := platform.entities.get(entity_id)),
            AbstractTemplateEntity,
        ):
            return template_entity.referenced_blueprint
    return None


def _blueprint_in_use(hass: HomeAssistant, blueprint_path: str) -> bool:
    """Return True if any template references the blueprint."""
    return len(templates_with_blueprint(hass, blueprint_path)) > 0


async def _reload_blueprint_templates(hass: HomeAssistant, blueprint_path: str) -> None:
    """Reload all templates that rely on a specific blueprint."""
    await hass.services.async_call(DOMAIN, TemplateService.RELOAD)


@singleton(DATA_BLUEPRINTS)
@callback
def async_get_blueprints(hass: HomeAssistant) -> blueprint.DomainBlueprints:
    """Get template blueprints."""
    from .config import TEMPLATE_BLUEPRINT_SCHEMA  # noqa: PLC0415

    return blueprint.DomainBlueprints(
        hass,
        DOMAIN,
        _LOGGER,
        _blueprint_in_use,
        _reload_blueprint_templates,
        TEMPLATE_BLUEPRINT_SCHEMA,
    )


@callback
def async_create_template_tracking_entities(
    entity_cls: type[Entity],
    async_add_entities: AddEntitiesCallback,
    hass: HomeAssistant,
    definitions: list[dict],
    unique_id_prefix: str | None,
) -> None:
    """Create the template tracking entities."""
    entities: list[Entity] = []
    for definition in definitions:
        unique_id = definition.get(CONF_UNIQUE_ID)
        if unique_id and unique_id_prefix:
            unique_id = f"{unique_id_prefix}-{unique_id}"
        entities.append(entity_cls(hass, definition, unique_id))  # type: ignore[call-arg]
    async_add_entities(entities)


def _get_config_breadcrumbs(config: ConfigType) -> str:
    """Try to coerce entity information from the config."""
    breadcrumb = "Template Entity"
    # Default entity id should be in most legacy configuration because
    # it's created from the legacy slug. Vacuum and Lock do not have a
    # slug, therefore we need to use the name or unique_id.
    if (default_entity_id := config.get(CONF_DEFAULT_ENTITY_ID)) is not None:
        breadcrumb = default_entity_id.split(".")[-1]
    elif (unique_id := config.get(CONF_UNIQUE_ID)) is not None:
        breadcrumb = f"unique_id: {unique_id}"
    elif (name := config.get(CONF_NAME)) and isinstance(name, template.Template):
        breadcrumb = name.template
    return breadcrumb


async def async_validate_block[_T](
    hass: HomeAssistant,
    validator: Callable[[HomeAssistant, list[ConfigType]], Coroutine[Any, Any, _T]],
    config: list[ConfigType],
) -> _T:
    """Validate triggers, conditions or actions.

    An exception which is not a validation error is a bug in the validator of
    an integration. It is logged and raised as a validation error, to not fail
    more than what is validated.
    """
    try:
        return await validator(hass, config)
    except probatio.Invalid, HomeAssistantError:
        raise
    except Exception as err:
        _LOGGER.exception("Unexpected error validating %s", config)
        raise unexpected_validation_error(err) from err


async def validate_actions_and_conditions_config(
    hass: HomeAssistant,
    config: ConfigType,
    script_options: tuple[str, ...] | None = None,
) -> bool:
    """Validate template entity actions and conditions.

    Returns True when all conditions and actions validate without error.
    When any condition or action fails, return False.
    """

    breadcrumb: str | None = None
    if (condition_config := config.pop(CONF_CONDITIONS, None)) is not None:
        try:
            config[CONF_CONDITIONS] = await async_validate_block(
                hass, async_validate_conditions_config, condition_config
            )
        except (probatio.Invalid, HomeAssistantError) as err:
            if not breadcrumb:
                breadcrumb = _get_config_breadcrumbs(config)
            _LOGGER.error(
                "The condition for %s failed to setup: %s",
                breadcrumb,
                _humanize(err, condition_config),
            )
            return False

    if not script_options:
        return True

    for script_option in script_options:
        if (script_config := config.pop(script_option, None)) is not None:
            try:
                config[script_option] = await async_validate_block(
                    hass, async_validate_actions_config, script_config
                )
            except (probatio.Invalid, HomeAssistantError) as err:
                if not breadcrumb:
                    breadcrumb = _get_config_breadcrumbs(config)
                _LOGGER.error(
                    "The '%s' actions for %s failed to setup: %s",
                    script_option,
                    breadcrumb,
                    _humanize(err, script_config),
                )
                return False

    return True


def async_create_platform_template_not_supported_issue(
    hass: HomeAssistant, domain: str
):
    """Create a platform: template not supported issue."""
    learn_more_url = (
        "https://www.home-assistant.io/integrations/template/"
        f"#{slugify(domain, separator='-')}"
    )
    async_create_platform_config_not_supported_issue(
        hass,
        DOMAIN,
        domain,
        yaml_config_under_integration_supported=True,
        learn_more_url=learn_more_url,
        logger=_LOGGER,
    )


async def async_setup_template_platform(
    hass: HomeAssistant,
    domain: str,
    config: ConfigType,
    state_entity_cls: type[TemplateEntity],
    trigger_entity_cls: type[TriggerEntity] | None,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None,
    script_options: tuple[str, ...] | None = None,
) -> None:
    """Set up the Template platform."""
    if discovery_info is None:
        # Legacy Configuration
        async_create_platform_template_not_supported_issue(hass, domain)
        return

    # Trigger Configuration
    if "coordinator" in discovery_info:
        if trigger_entity_cls:
            if trigger_entities := [
                trigger_entity_cls(hass, discovery_info["coordinator"], entity_config)
                for entity_config in discovery_info["entities"]
                if await validate_actions_and_conditions_config(
                    hass, entity_config, script_options
                )
            ]:
                async_add_entities(trigger_entities)
        else:
            raise PlatformNotReady(
                f"The template {domain} platform doesn't support trigger entities"
            )
        return

    # Modern Configuration
    if state_entities := [
        entity_config
        for entity_config in discovery_info["entities"]
        if await validate_actions_and_conditions_config(
            hass, entity_config, script_options
        )
    ]:
        async_create_template_tracking_entities(
            state_entity_cls,
            async_add_entities,
            hass,
            state_entities,
            discovery_info["unique_id"],
        )


def migrate_entry_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """Return config entry options of an older version in the current format."""
    migrated = dict(options)
    # The "advanced_options" section was renamed to "additional_options"
    if (additional := migrated.pop("advanced_options", None)) is not None:
        migrated[CONF_ADDITIONAL_OPTIONS] = additional
    # Options in UI sections are stored flat
    migrated |= migrated.pop(CONF_ADDITIONAL_OPTIONS, {})
    return migrated


async def async_setup_template_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    state_entity_cls: type[TemplateEntity],
    config_schema: probatio.Schema | probatio.All,
    replace_value_template: bool = False,
    script_options: tuple[str, ...] | None = None,
) -> None:
    """Setup the Template from a config entry."""
    options = dict(config_entry.options)
    options.pop("template_type")

    if replace_value_template and CONF_VALUE_TEMPLATE in options:
        options[CONF_STATE] = options.pop(CONF_VALUE_TEMPLATE)

    validated_config = config_schema(options)
    if await validate_actions_and_conditions_config(
        hass, validated_config, script_options
    ):
        async_add_entities(
            [state_entity_cls(hass, validated_config, config_entry.entry_id)]
        )


def async_setup_template_preview[T: TemplateEntity](
    hass: HomeAssistant,
    name: str,
    config: ConfigType,
    state_entity_cls: type[T],
    schema: probatio.Schema | probatio.All,
    replace_value_template: bool = False,
) -> T:
    """Setup the Template preview."""
    if replace_value_template and CONF_VALUE_TEMPLATE in config:
        config[CONF_STATE] = config.pop(CONF_VALUE_TEMPLATE)

    validated_config = schema(config | {CONF_NAME: name})
    return state_entity_cls(hass, validated_config, None)


def _humanize(err: Exception, data: Any) -> str:
    """Humanize probatio.Invalid, stringify other exceptions."""
    if isinstance(err, probatio.Invalid):
        return humanize_error(data, err)
    return str(err)


async def process_config(hass: HomeAssistant, hass_config: ConfigType) -> None:
    """Process config."""
    coordinators = hass.data.pop(DATA_COORDINATORS, None)

    # Remove old ones
    if coordinators:
        for coordinator in coordinators:
            await coordinator.async_shutdown()

    async def init_coordinator(
        hass: HomeAssistant, conf_section: dict[str, Any]
    ) -> TriggerUpdateCoordinator:
        coordinator = TriggerUpdateCoordinator(hass, conf_section)
        await coordinator.async_setup(hass_config)
        return coordinator

    coordinator_tasks: list[Coroutine[Any, Any, TriggerUpdateCoordinator]] = []

    for conf_section in hass_config[DOMAIN]:
        if CONF_TRIGGERS in conf_section:
            if actions_config := conf_section.get(CONF_ACTIONS):
                try:
                    conf_section[CONF_ACTIONS] = await async_validate_block(
                        hass, async_validate_actions_config, actions_config
                    )
                except (probatio.Invalid, HomeAssistantError) as err:
                    breadcrumb = "template section"
                    if (unique_id := conf_section.get(CONF_UNIQUE_ID)) is not None:
                        breadcrumb = f"template section with unique_id: {unique_id}"

                    _LOGGER.error(
                        "The 'actions' for %s failed to setup: %s",
                        breadcrumb,
                        _humanize(err, actions_config),
                    )

                    continue

            coordinator_tasks.append(init_coordinator(hass, conf_section))
            continue

        for platform_domain in PLATFORMS:
            if platform_domain in conf_section:
                hass.async_create_task(
                    discovery.async_load_platform(
                        hass,
                        platform_domain,
                        DOMAIN,
                        {
                            "unique_id": conf_section.get(CONF_UNIQUE_ID),
                            "entities": [
                                {
                                    **entity_conf,
                                    "raw_blueprint_inputs": (
                                        conf_section.raw_blueprint_inputs
                                    ),
                                    "raw_configs": conf_section.raw_config,
                                }
                                for entity_conf in conf_section[platform_domain]
                            ],
                        },
                        hass_config,
                    ),
                    eager_start=True,
                )

    if coordinator_tasks:
        hass.data[DATA_COORDINATORS] = await asyncio.gather(*coordinator_tasks)
