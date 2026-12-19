"""Custom serializer for KNX schemas."""

from typing import Any, cast

import probatio
from probatio import UNSUPPORTED, to_field_list

from homeassistant.const import Platform
from homeassistant.helpers import selector

from .entity_store_schema import KNX_SCHEMA_FOR_PLATFORM, REGISTRY_SCHEMA_FOR_PLATFORM
from .knx_selector import (
    AllSerializeFirst,
    GroupSelectSchema,
    KNXSelectorBase,
    knx_selector_in,
)


def knx_serializer(schema: Any) -> Any:
    """Serialize KNX schema."""
    if isinstance(schema, GroupSelectSchema):
        return [
            cast(
                dict[str, Any],  # GroupSelectOption converts to a dict with subschema
                to_field_list(option, custom_serializer=knx_serializer),
            )
            for option in schema.validators
        ]
    if isinstance(schema, KNXSelectorBase):
        result = schema.serialize()
        if schema.serialize_subschema:
            result["schema"] = to_field_list(
                schema.schema, custom_serializer=knx_serializer
            )
        return result
    if isinstance(schema, AllSerializeFirst):
        return to_field_list(schema.validators[0], custom_serializer=knx_serializer)
    if isinstance(schema, probatio.All):
        # a dataclass field: the selector in `Annotated` metadata defines the
        # field, the type annotation and `Coerce` are validation-only
        if (field_selector := knx_selector_in(schema.validators)) is not None:
            return knx_serializer(field_selector)

    if isinstance(schema, selector.Selector):
        return schema.serialize() | {"type": "ha_selector"}

    return UNSUPPORTED


def get_serialized_schema(
    platform: Platform,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Get the schema for a specific platform."""
    if knx_schema := KNX_SCHEMA_FOR_PLATFORM.get(platform):
        return to_field_list(knx_schema, custom_serializer=knx_serializer)
    return None


def get_serialized_registry_schema(platform: Platform) -> list[dict[str, Any]]:
    """Get the form fields of the registry options of a new entity."""
    return cast(
        list[dict[str, Any]],
        to_field_list(
            REGISTRY_SCHEMA_FOR_PLATFORM[platform], custom_serializer=knx_serializer
        ),
    )
