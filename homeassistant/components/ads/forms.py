"""The forms of the entity types a device added in the UI can have.

A form lists its fields under the keys of the type's YAML configuration, so a
device added in the UI holds the same data as a YAML entity. The fields of a
section are shown together, collapsed until one of them has a value.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import probatio

from homeassistant.const import CONF_NAME, Platform
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import Selector, TextSelector

from .const import BOOL_SYMBOL_TYPES, CONF_ADS_VAR


class VariableKind(StrEnum):
    """What a variable must be on the PLC; the error of a field names it."""

    BOOL = "bool"


# The types the PLC reports for a variable of a kind.
SYMBOL_TYPES = {VariableKind.BOOL: BOOL_SYMBOL_TYPES}


@dataclass(frozen=True, kw_only=True)
class FormField:
    """A field of a form."""

    key: str
    required: bool = False
    # None shows the field above the sections.
    section: str | None = None


@dataclass(frozen=True, kw_only=True)
class VariableField(FormField):
    """A field for a PLC variable the entity reads or writes."""

    kind: VariableKind


@dataclass(frozen=True, kw_only=True)
class SettingField(FormField):
    """A field for a setting that is not a PLC variable."""

    selector: Selector[Any]


def _is_empty(value: Any) -> bool:
    """Return True for a field left empty or a toggle that is off, but not for 0."""
    return value is None or value is False or value == ""


@dataclass(frozen=True, kw_only=True)
class EntityForm:
    """The form of an entity type."""

    fields: tuple[VariableField | SettingField, ...]
    # Returns the errors of fields whose values do not work together.
    check: Callable[[Mapping[str, Any]], dict[str, str]] | None = None

    def build_schema(self, suggested: Mapping[str, Any]) -> probatio.Schema:
        """Return the schema of the form, with sections that hold a value open."""
        # The device is the user's own; nothing on the PLC names it.
        # pylint: disable-next=home-assistant-config-flow-name-field
        schema: dict[Any, Any] = {probatio.Required(CONF_NAME): TextSelector()}
        sections: dict[str, dict[Any, Any]] = {}
        for field in self.fields:
            marker = probatio.Required if field.required else probatio.Optional
            target = (
                schema
                if field.section is None
                else sections.setdefault(field.section, {})
            )
            target[marker(field.key)] = (
                field.selector if isinstance(field, SettingField) else TextSelector()
            )
        for name, fields in sections.items():
            schema[probatio.Required(name)] = section(
                probatio.Schema(fields),
                {"collapsed": all(map(_is_empty, suggested.get(name, {}).values()))},
            )
        return probatio.Schema(schema)

    def error_key(self, key: str) -> str:
        """Return where the error of a field is shown.

        The frontend shows no errors inside a section, only on the section.
        """
        return next(
            (field.section or field.key for field in self.fields if field.key == key),
            # An error of the whole form.
            key,
        )

    def flatten(self, user_input: Mapping[str, Any]) -> dict[str, Any]:
        """Return the values of the form, without sections and empty fields."""
        values: dict[str, Any] = {}
        for field in self.fields:
            source = user_input if field.section is None else user_input[field.section]
            value = source.get(field.key)
            if field.required or not _is_empty(value):
                values[field.key] = value
        return values

    def nest(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Return values shaped as the form, with its sections."""
        nested: dict[str, Any] = {}
        for field in self.fields:
            if field.key not in values:
                continue
            target = (
                nested
                if field.section is None
                else nested.setdefault(field.section, {})
            )
            target[field.key] = values[field.key]
        return nested


FORMS: dict[Platform, EntityForm] = {
    Platform.SWITCH: EntityForm(
        fields=(
            VariableField(key=CONF_ADS_VAR, kind=VariableKind.BOOL, required=True),
        ),
    ),
}
