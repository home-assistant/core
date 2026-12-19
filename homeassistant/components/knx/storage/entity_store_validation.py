"""KNX entity store validation."""

from collections.abc import Callable
from functools import partial
from typing import Any, Literal, TypedDict

import probatio
from xknxproject.models import Space

from homeassistant.const import CONF_DEVICE_CLASS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar

from ..const import KNX_MODULE_KEY
from .const import (
    CONF_AREA,
    CONF_AREA_FROM_SPACE,
    CONF_AREA_ID,
    CONF_DATA,
    CONF_REGISTRY,
)
from .entity_store_schema import (
    ENTITY_STORE_DATA_SCHEMA,
    REGISTRY_SCHEMA_FOR_PLATFORM,
    KnxEntityData,
)
from .entity_suggestions import async_get_project_locations
from .entity_suggestions.areas import async_suggested_areas, space_names
from .entity_suggestions.const import SuggestedArea


class _ErrorDescription(TypedDict):
    path: list[str]
    message: str
    code: str | None
    translation_key: str | None
    placeholders: dict[str, Any]
    context: dict[str, Any]
    secret: bool


class EntityStoreValidationError(TypedDict):
    """Negative entity store validation result."""

    success: Literal[False]
    error_base: str
    errors: list[_ErrorDescription]


class RegistryAreaOption(TypedDict, total=False):
    """Area of a new entity - one of both keys."""

    area_id: str
    # identifier of a space of the project; its area is created if missing
    area_from_space: str


class EntityRegistryOptions(TypedDict, total=False):
    """Applied once to the registry entry of a new entity, not kept in the store."""

    area: RegistryAreaOption
    device_class: str


class EntityStoreValidationSuccess(TypedDict):
    """Positive entity store validation result."""

    success: Literal[True]
    entity_id: str | None


def parse_invalid(exc: probatio.Invalid) -> _ErrorDescription:
    """Parse a probatio.Invalid exception."""
    description = exc.as_dict()
    # path items are str or probatio.Marker; the frontend matches them against config keys
    description["path"] = [str(path) for path in description["path"]]
    return description  # type: ignore[return-value]


def validate_config_store_data[T](schema: Callable[[dict], T], entity_data: dict) -> T:
    """Validate data for config store.

    Return validated data or raise EntityStoreValidationException.
    """
    try:
        # return so defaults are applied
        return schema(entity_data)
    except probatio.Invalid as exc:
        errors = exc.errors if isinstance(exc, probatio.MultipleInvalid) else [exc]
        raise EntityStoreValidationException(
            validation_error={
                "success": False,
                "error_base": str(exc),
                "errors": [parse_invalid(invalid) for invalid in errors],
            }
        ) from exc


def validate_entity_data(entity_data: dict) -> dict:
    """Validate entity data.

    Return validated data or raise EntityStoreValidationException.
    """
    return validate_config_store_data(  # type: ignore[no-any-return]
        ENTITY_STORE_DATA_SCHEMA, entity_data
    )


async def async_validate_registry_options(
    hass: HomeAssistant,
    platform: Platform,
    options: EntityRegistryOptions | None,
    data: KnxEntityData[Any],
) -> tuple[str | SuggestedArea | None, str | None]:
    """Return the area and the device class to apply to a new entity.

    The area is an area id, or a suggested area to get or create.
    Raise EntityStoreValidationException if the options can't be applied.
    """
    # wrapped for the error paths - the options are sent in the data of the entity
    validated: dict[str, Any] = validate_config_store_data(
        probatio.Schema(
            {CONF_DATA: {CONF_REGISTRY: REGISTRY_SCHEMA_FOR_PLATFORM[platform]}}
        ),
        {CONF_DATA: {CONF_REGISTRY: {} if options is None else options}},
    )[CONF_DATA][CONF_REGISTRY]
    area_option: RegistryAreaOption = validated.get(CONF_AREA, {})
    locations: dict[str, Space] = {}
    if CONF_AREA_FROM_SPACE in area_option:
        locations = await async_get_project_locations(hass.data[KNX_MODULE_KEY])
    area = validate_config_store_data(
        partial(_registry_area, hass, data, locations), dict(area_option)
    )
    return area, validated.get(CONF_DEVICE_CLASS)


def _registry_area(
    hass: HomeAssistant,
    data: KnxEntityData[Any],
    locations: dict[str, Space],
    area_option: dict[str, str],
) -> str | SuggestedArea | None:
    """Return the area of the registry options or raise probatio.Invalid."""
    area: str | SuggestedArea | None = None
    if (area_id := area_option.get(CONF_AREA_ID)) is not None:
        if ar.async_get(hass).async_get_area(area_id) is None:
            raise probatio.Invalid(
                f"Area {area_id} not found",
                path=[CONF_DATA, CONF_REGISTRY, CONF_AREA, CONF_AREA_ID],
                translation_key="area_not_found",
                placeholders={"area_id": area_id},
            )
        area = area_id
    elif (space_id := area_option.get(CONF_AREA_FROM_SPACE)) is not None:
        if (area := async_suggested_areas(hass, locations).get(space_id)) is None:
            found = space_id in space_names(locations)
            raise probatio.Invalid(
                f"Space {space_id} has no area"
                if found
                else f"Space {space_id} not found",
                path=[CONF_DATA, CONF_REGISTRY, CONF_AREA, CONF_AREA_FROM_SPACE],
                translation_key="space_without_area" if found else "space_not_found",
                placeholders={"space_id": space_id},
            )
    entity = data.entity
    if area is not None and entity.device_info is not None and not entity.name:
        # the entity registry refuses an own area for the main entity of a device
        raise probatio.Invalid(
            "An entity without a name of its own takes the area of its device",
            path=[CONF_DATA, CONF_REGISTRY, CONF_AREA],
            translation_key="area_of_device_entity",
        )
    return area


class EntityStoreValidationException(Exception):
    """Entity store validation exception."""

    def __init__(self, validation_error: EntityStoreValidationError) -> None:
        """Initialize."""
        super().__init__(validation_error)
        self.validation_error = validation_error
