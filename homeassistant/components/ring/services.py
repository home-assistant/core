"""Actions for the Ring integration."""

from enum import StrEnum

import probatio

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN


class RingService(StrEnum):
    """Ring actions."""

    GET_RECORDING_FRAME = "get_recording_frame"


class RingServiceArgument(StrEnum):
    """Ring action fields."""

    RECORDING_ID = "recording_id"
    OFFSET_MS = "offset_ms"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the recording frame action."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        RingService.GET_RECORDING_FRAME,
        entity_domain=CAMERA_DOMAIN,
        admin_only=True,
        schema={
            probatio.Required(RingServiceArgument.RECORDING_ID): probatio.All(
                cv.string, probatio.Match(r"^[0-9]+\Z")
            ),
            probatio.Required(RingServiceArgument.OFFSET_MS): probatio.All(
                cv.string, probatio.Match(r"^[0-9]+\Z"), probatio.Coerce(int)
            ),
        },
        func="async_get_recording_frame",
        supports_response=SupportsResponse.ONLY,
    )
