"""Services for the light integration."""

from functools import partial
from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import VolDictType

from .const import (
    DATA_COMPONENT,
    DOMAIN,
    LIGHT_TURN_OFF_SCHEMA,
    LIGHT_TURN_ON_SCHEMA,
    LightService,
    LightServiceArgument,
)
from .helper import (
    filter_turn_off_params,
    filter_turn_on_params,
    preprocess_turn_on_alternatives,
    process_turn_off_params,
    process_turn_on_params,
)

if TYPE_CHECKING:
    from .entity import LightEntity


def _preprocess_data(hass: HomeAssistant, data: dict[str, Any]) -> VolDictType:
    """Preprocess the service data."""
    base: VolDictType = {
        entity_field: data.pop(entity_field)  # type: ignore[arg-type]
        for entity_field in cv.ENTITY_SERVICE_FIELDS
        if entity_field in data
    }

    if (
        white := data.get(LightServiceArgument.WHITE)
    ) is not None and white is not True:
        async_create_issue(
            hass,
            DOMAIN,
            "deprecated_white_brightness",
            breaks_in_ha_version="2027.7.0",
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_white_brightness",
        )

    preprocess_turn_on_alternatives(hass, data)
    base["params"] = data
    return base


async def _async_handle_light_on_service(light: LightEntity, call: ServiceCall) -> None:
    """Handle turning a light on.

    If brightness is set to 0, this service will turn the light off.
    """
    params = process_turn_on_params(light.hass, light, call.data["params"])

    if (
        params.get(LightServiceArgument.BRIGHTNESS) == 0
        or params.get(LightServiceArgument.WHITE) == 0
    ):
        await _async_handle_light_off_service(light, call)
    else:
        await light.async_turn_on(**filter_turn_on_params(light, params))


async def _async_handle_light_off_service(
    light: LightEntity, call: ServiceCall
) -> None:
    """Handle turning off a light."""
    params = process_turn_off_params(light.hass, light, call.data["params"])

    await light.async_turn_off(**filter_turn_off_params(light, params))


async def _async_handle_toggle_service(light: LightEntity, call: ServiceCall) -> None:
    """Handle toggling a light."""
    await light.async_toggle(**call.data["params"])


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the light services."""
    component = hass.data[DATA_COMPONENT]

    component.async_register_entity_service(
        LightService.TURN_ON,
        probatio.All(
            cv.make_entity_service_schema(LIGHT_TURN_ON_SCHEMA),
            partial(_preprocess_data, hass),
        ),
        _async_handle_light_on_service,
    )

    component.async_register_entity_service(
        LightService.TURN_OFF,
        probatio.All(
            cv.make_entity_service_schema(LIGHT_TURN_OFF_SCHEMA),
            partial(_preprocess_data, hass),
        ),
        _async_handle_light_off_service,
    )

    component.async_register_entity_service(
        LightService.TOGGLE,
        probatio.All(
            cv.make_entity_service_schema(LIGHT_TURN_ON_SCHEMA),
            partial(_preprocess_data, hass),
        ),
        _async_handle_toggle_service,
    )
