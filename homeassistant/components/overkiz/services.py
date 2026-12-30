"""Services for the Overkiz integration."""

from typing import TYPE_CHECKING, cast

import probatio
from pyoverkiz.enums import UIWidget

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN, CoverEntityFeature
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, OverkizService, OverkizServiceArgument
from .entity import OverkizEntity

if TYPE_CHECKING:
    from .climate.atlantic_pass_apc_zone_control import AtlanticPassAPCZoneControl

POSITION_MIN = 0
POSITION_MAX = 100


def _zone_control(entity: Entity) -> AtlanticPassAPCZoneControl:
    """Return the entity when it is a zone control, the only one with an absence."""
    if (
        not isinstance(entity, OverkizEntity)
        or entity.device.widget != UIWidget.ATLANTIC_PASS_APC_ZONE_CONTROL
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="absence_not_supported",
            translation_placeholders={"entity_id": entity.entity_id},
        )
    return cast("AtlanticPassAPCZoneControl", entity)


async def _async_set_absence(entity: Entity, call: ServiceCall) -> None:
    """Plan an absence on a zone control."""
    await _zone_control(entity).async_set_absence(
        call.data.get(OverkizServiceArgument.START),
        call.data[OverkizServiceArgument.END],
    )


async def _async_cancel_absence(entity: Entity, call: ServiceCall) -> None:
    """Cancel the absence of a zone control."""
    await _zone_control(entity).async_cancel_absence()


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
        OverkizService.SET_ABSENCE,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Optional(OverkizServiceArgument.START): cv.datetime,
            probatio.Required(OverkizServiceArgument.END): cv.datetime,
        },
        func=_async_set_absence,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        OverkizService.CANCEL_ABSENCE,
        entity_domain=CLIMATE_DOMAIN,
        schema=None,
        func=_async_cancel_absence,
    )
