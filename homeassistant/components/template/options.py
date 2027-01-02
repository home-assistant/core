"""Option definitions shared by the YAML schema, config entry schema and UI flow."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.const import Platform
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.helpers.schema_config_entry_flow import SchemaFlowError
from homeassistant.helpers.selector import Selector

from .schemas import (
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA,
    make_template_entity_common_schema,
)
from .validators import BlockedTemplateAttributes

OPTIMISTIC_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=["on", "off"],
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="optimistic",
    )
)

_SELECTOR_VALIDATORS: dict[type[Selector], Callable[[Any], Any]] = {
    selector.ActionSelector: cv.SCRIPT_SCHEMA,
    selector.BooleanSelector: cv.boolean,
    selector.TemplateSelector: cv.template,
}


@dataclass(frozen=True, kw_only=True)
class TemplateOption:
    """An option of a template entity.

    An option without a selector is not shown in the UI. A deprecated option is
    only shown, read only, when it is stored.
    """

    selector: Selector | None = None
    validator: Callable[[Any], Any] | None = None
    required: bool = False
    inclusive: str | None = None
    section: str | None = None
    reconfigurable: bool = True
    deprecated: bool = False

    def __post_init__(self) -> None:
        """Make sure the option can be validated and has one marker."""
        if self.validator is None and type(self.selector) not in _SELECTOR_VALIDATORS:
            raise ValueError("A validator is required for this selector")
        if self.required and self.inclusive is not None:
            raise ValueError("A required option cannot be in an inclusive group")

    @property
    def config_validator(self) -> Callable[[Any], Any]:
        """Return the validator of the YAML and config entry option."""
        if self.validator is not None:
            return self.validator
        if TYPE_CHECKING:
            assert self.selector is not None
        return _SELECTOR_VALIDATORS[type(self.selector)]

    def marker(self, key: str) -> probatio.Marker:
        """Return the schema marker of the option."""
        if self.required:
            return probatio.Required(key)
        if self.inclusive is not None:
            return probatio.Inclusive(key, self.inclusive)
        return probatio.Optional(key)


@dataclass(frozen=True, kw_only=True)
class Rule:
    """A rule between options.

    The flow raises the error and the preview shows it on the field. A flow only
    rule is not applied to YAML and config entries, for example while breaking it
    is only deprecated there.
    """

    validator: Callable[[dict[str, Any]], dict[str, Any]]
    error: str
    field: str
    flow_only: bool = False


def collapsible_section(fields: dict[probatio.Marker, Any]) -> section:
    """Return a section that is collapsed unless it has a required field."""
    collapsed = not any(isinstance(key, probatio.Required) for key in fields)
    return section(probatio.Schema(fields), {"collapsed": collapsed})


@dataclass(frozen=True, kw_only=True)
class TemplatePlatformOptions:
    """The options of a template platform and the rules between them."""

    domain: Platform
    options: Mapping[str, TemplateOption]
    rules: tuple[Rule, ...] = ()

    @property
    def _validators(self) -> tuple[Callable[[dict[str, Any]], dict[str, Any]], ...]:
        return tuple(rule.validator for rule in self.rules if not rule.flow_only)

    def with_hidden_options(
        self, user_input: Mapping[str, Any], stored_options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Add the stored options the options flow form does not show or send."""
        hidden = {
            key: stored_options[key]
            for key, option in self.options.items()
            if key in stored_options
            and (
                option.selector is None
                or not option.reconfigurable
                or option.deprecated
            )
        }
        return hidden | dict(user_input)

    def _schema(self) -> probatio.Schema:
        return probatio.Schema(
            {
                option.marker(key): option.config_validator
                for key, option in self.options.items()
            }
        )

    def yaml_schema(
        self,
        default_name: str,
        blocked_attributes: BlockedTemplateAttributes | None = None,
    ) -> probatio.All:
        """Return the schema of a YAML entity."""
        return probatio.All(
            self._schema().extend(
                make_template_entity_common_schema(
                    self.domain, default_name, blocked_attributes
                ).schema
            ),
            *self._validators,
        )

    def config_entry_schema(self) -> probatio.All:
        """Return the schema of a config entry entity."""
        return probatio.All(
            self._schema().extend(TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA.schema),
            *self._validators,
        )

    def validate_flow_input(
        self, user_input: Mapping[str, Any], stored_options: Mapping[str, Any]
    ) -> None:
        """Raise the error of the first rule the flow input breaks."""
        config = self.with_hidden_options(user_input, stored_options)
        for rule in self.rules:
            try:
                rule.validator(config)
            except probatio.Invalid as err:
                raise SchemaFlowError(rule.error) from err

    def preview_errors(
        self, user_input: Mapping[str, Any], stored_options: Mapping[str, Any]
    ) -> dict[str, str]:
        """Return the errors of the rules the preview input breaks, by field."""
        config = self.with_hidden_options(user_input, stored_options)
        errors: dict[str, str] = {}
        for rule in self.rules:
            try:
                rule.validator(config)
            except probatio.Invalid as err:
                errors.setdefault(rule.field, str(err.msg))
        return errors

    def flow_schema(
        self, flow_type: str, stored_options: Mapping[str, Any]
    ) -> dict[probatio.Marker, Any]:
        """Return the fields of the config or options flow form.

        A section is placed where its first option is.
        """
        # A section is (section key, None) until all its fields are known
        fields: list[tuple[probatio.Marker | str, Any]] = []
        sections: dict[str, dict[probatio.Marker, Any]] = {}
        for key, option in self.options.items():
            if option.selector is None or (
                flow_type == "options" and not option.reconfigurable
            ):
                continue
            option_selector = option.selector
            if option.deprecated:
                if key not in stored_options:
                    continue
                option_selector = type(option_selector)(
                    {**option_selector.config, "read_only": True}
                )
            if option.section is None:
                fields.append((option.marker(key), option_selector))
                continue
            if option.section not in sections:
                sections[option.section] = {}
                fields.append((option.section, None))
            sections[option.section][option.marker(key)] = option_selector

        schema: dict[probatio.Marker, Any] = {}
        for field_key, value in fields:
            if isinstance(field_key, probatio.Marker):
                schema[field_key] = value
                continue
            section_fields = sections[field_key]
            required = any(
                isinstance(field, probatio.Required) for field in section_fields
            )
            marker = (
                probatio.Required(field_key)
                if required
                else probatio.Optional(field_key)
            )
            schema[marker] = collapsible_section(section_fields)
        return schema
