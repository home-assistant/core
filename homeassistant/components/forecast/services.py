"""Services of the Forecast integration."""

import probatio

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN, ForecastService, ForecastServiceArgument
from .helpers import async_get_forecast
from .models import NoForecastError

SERVICE_GET_FORECAST_SCHEMA = probatio.Schema(
    {
        probatio.Required(ForecastServiceArgument.ENTITY_ID): cv.entity_domain(
            SENSOR_DOMAIN
        ),
        probatio.Optional(ForecastServiceArgument.START_TIME): cv.datetime,
        probatio.Optional(ForecastServiceArgument.END_TIME): cv.datetime,
    }
)


async def _async_get_forecast(call: ServiceCall) -> ServiceResponse:
    """Return the forecast of a sensor, by its entity ID."""
    hass = call.hass
    entity_id: str = call.data[ForecastServiceArgument.ENTITY_ID]
    start_time = call.data.get(ForecastServiceArgument.START_TIME)
    end_time = call.data.get(ForecastServiceArgument.END_TIME)

    if call.context.user_id:
        if (user := await hass.auth.async_get_user(call.context.user_id)) is None:
            raise UnknownUser(context=call.context)
        if not user.permissions.check_entity(entity_id, POLICY_READ):
            raise Unauthorized(
                context=call.context, entity_id=entity_id, permission=POLICY_READ
            )

    try:
        forecast = await async_get_forecast(
            hass,
            entity_id,
            start_time=start_time and dt_util.as_utc(start_time),
            end_time=end_time and dt_util.as_utc(end_time),
        )
    except NoForecastError as err:
        raise ServiceValidationError(
            translation_domain=err.translation_domain,
            translation_key=err.translation_key,
            translation_placeholders=err.translation_placeholders,
        ) from err
    return {entity_id: {"forecast": forecast.as_dict()}}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services of the Forecast integration."""
    hass.services.async_register(
        DOMAIN,
        ForecastService.GET_FORECAST,
        _async_get_forecast,
        schema=SERVICE_GET_FORECAST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
