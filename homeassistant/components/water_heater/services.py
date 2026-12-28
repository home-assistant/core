"""Services for the water_heater integration."""

from typing import TYPE_CHECKING

import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.temperature import display_temp, snap_temperature_to_step
from homeassistant.helpers.typing import VolDictType
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    DATA_COMPONENT,
    DOMAIN,
    WaterHeaterEntityFeature,
    WaterHeaterService,
    WaterHeaterServiceArgument,
)

if TYPE_CHECKING:
    from .entity import WaterHeaterEntity

CONVERTIBLE_ATTRIBUTE = [WaterHeaterServiceArgument.TEMPERATURE]


SET_AWAY_MODE_SCHEMA: VolDictType = {
    probatio.Required(WaterHeaterServiceArgument.AWAY_MODE): cv.boolean,
}


SET_TEMPERATURE_SCHEMA: VolDictType = {
    probatio.Required(
        WaterHeaterServiceArgument.TEMPERATURE, "temperature"
    ): probatio.Coerce(float),
    probatio.Optional(WaterHeaterServiceArgument.OPERATION_MODE): cv.string,
}


SET_OPERATION_MODE_SCHEMA: VolDictType = {
    probatio.Required(WaterHeaterServiceArgument.OPERATION_MODE): cv.string,
}


async def _async_service_away_mode(
    entity: WaterHeaterEntity, service: ServiceCall
) -> None:
    """Handle away mode service."""
    if service.data[WaterHeaterServiceArgument.AWAY_MODE]:
        await entity.async_turn_away_mode_on()
    else:
        await entity.async_turn_away_mode_off()


async def _async_service_temperature_set(
    entity: WaterHeaterEntity, service: ServiceCall
) -> None:
    """Handle set temperature service."""
    hass = entity.hass
    kwargs = {}
    min_temp = entity.min_temp
    max_temp = entity.max_temp
    temp_unit = entity.native_temperature_unit

    # min_temp and max_temp are shown converted to the configured unit and
    # rounded to the precision, so a limit picked in the UI can be slightly
    # outside the native range. Accept the shown limits and clamp to the
    # native range, but reject requests beyond the shown limits.
    shown_min_temp = display_temp(hass, min_temp, temp_unit, entity.precision)
    shown_max_temp = display_temp(hass, max_temp, temp_unit, entity.precision)

    for value, temp in service.data.items():
        if value in CONVERTIBLE_ATTRIBUTE:
            converted = TemperatureConverter.convert(
                temp,
                hass.config.units.temperature_unit,
                temp_unit,
            )
            if (converted < min_temp and temp < shown_min_temp) or (
                converted > max_temp and temp > shown_max_temp
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="temp_out_of_range",
                    translation_placeholders={
                        "check_temp": str(temp),
                        "min_temp": str(shown_min_temp),
                        "max_temp": str(shown_max_temp),
                    },
                )
            if hass.config.units.temperature_unit != temp_unit:
                converted = snap_temperature_to_step(
                    converted, entity.target_temperature_step
                )
            kwargs[value] = min(max(converted, min_temp), max_temp)
        else:
            kwargs[value] = temp

    await entity.async_set_temperature(**kwargs)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the water_heater services."""
    component = hass.data[DATA_COMPONENT]

    component.async_register_entity_service(
        WaterHeaterService.TURN_ON,
        None,
        "async_turn_on",
        [WaterHeaterEntityFeature.ON_OFF],
    )
    component.async_register_entity_service(
        WaterHeaterService.TURN_OFF,
        None,
        "async_turn_off",
        [WaterHeaterEntityFeature.ON_OFF],
    )
    component.async_register_entity_service(
        WaterHeaterService.SET_AWAY_MODE,
        SET_AWAY_MODE_SCHEMA,
        _async_service_away_mode,
        [WaterHeaterEntityFeature.AWAY_MODE],
    )
    component.async_register_entity_service(
        WaterHeaterService.SET_TEMPERATURE,
        SET_TEMPERATURE_SCHEMA,
        _async_service_temperature_set,
        [WaterHeaterEntityFeature.TARGET_TEMPERATURE],
    )
    component.async_register_entity_service(
        WaterHeaterService.SET_OPERATION_MODE,
        SET_OPERATION_MODE_SCHEMA,
        "async_handle_set_operation_mode",
        [WaterHeaterEntityFeature.OPERATION_MODE],
    )
