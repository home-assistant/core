"""Services for the Overkiz integration."""

from typing import TYPE_CHECKING, Any, cast

import probatio
from pyoverkiz.enums import UIWidget

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN, CoverEntityFeature
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.entity import Entity
from homeassistant.util.json import JsonValueType

from .const import (
    DOMAIN,
    TIME_PROGRAM_DAYS,
    TIME_PROGRAM_PERIODS_PER_DAY,
    TIME_PROGRAM_STATES,
    OverkizService,
    OverkizServiceArgument,
)
from .entity import OverkizEntity

if TYPE_CHECKING:
    from .climate.atlantic_pass_apc_zone_control import AtlanticPassAPCZoneControl

POSITION_MIN = 0
POSITION_MAX = 100

TIME_PROGRAM_PERIOD_SCHEMA: dict[Any, Any] = {
    probatio.Required(OverkizServiceArgument.START): cv.time,
    probatio.Required(OverkizServiceArgument.END): cv.time,
}


def _zone_control(entity: Entity) -> AtlanticPassAPCZoneControl:
    """Return the entity when it is a zone control, the only one with time programs."""
    if (
        not isinstance(entity, OverkizEntity)
        or entity.device.widget != UIWidget.ATLANTIC_PASS_APC_ZONE_CONTROL
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="time_programs_not_supported",
            translation_placeholders={"entity_id": entity.entity_id},
        )
    return cast("AtlanticPassAPCZoneControl", entity)


async def _async_get_time_programs(
    entity: Entity, call: ServiceCall
) -> ServiceResponse:
    """Return the time programs of a zone control."""
    return {
        "time_programs": cast(JsonValueType, _zone_control(entity).get_time_programs())
    }


async def _async_set_time_program(entity: Entity, call: ServiceCall) -> None:
    """Set a time program of a zone control."""
    await _zone_control(entity).async_set_time_program(
        call.data[OverkizServiceArgument.PROGRAM],
        call.data[OverkizServiceArgument.SCHEDULE],
    )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services for the Overkiz integration."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        OverkizService.SET_COVER_POSITION_AND_TILT,
        entity_domain=COVER_DOMAIN,
        schema={
            probatio.Required(OverkizServiceArgument.POSITION): probatio.All(
                probatio.Coerce(int), probatio.Range(min=POSITION_MIN, max=POSITION_MAX)
            ),
            probatio.Required(OverkizServiceArgument.TILT_POSITION): probatio.All(
                probatio.Coerce(int), probatio.Range(min=POSITION_MIN, max=POSITION_MAX)
            ),
        },
        func="async_set_cover_position_and_tilt",
        required_features=[
            CoverEntityFeature.SET_POSITION | CoverEntityFeature.SET_TILT_POSITION
        ],
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        OverkizService.GET_TIME_PROGRAMS,
        entity_domain=CLIMATE_DOMAIN,
        schema=None,
        func=_async_get_time_programs,
        supports_response=SupportsResponse.ONLY,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        OverkizService.SET_TIME_PROGRAM,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Required(OverkizServiceArgument.PROGRAM): probatio.All(
                probatio.Coerce(int), probatio.In(TIME_PROGRAM_STATES)
            ),
            probatio.Required(OverkizServiceArgument.SCHEDULE): probatio.All(
                {
                    probatio.Optional(day): probatio.All(
                        [TIME_PROGRAM_PERIOD_SCHEMA],
                        probatio.Length(max=TIME_PROGRAM_PERIODS_PER_DAY),
                    )
                    for day in TIME_PROGRAM_DAYS
                },
                probatio.Length(min=1),
            ),
        },
        func=_async_set_time_program,
    )
