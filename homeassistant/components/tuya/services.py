"""Services for Tuya integration."""

from enum import StrEnum
from typing import Any

import probatio
from tuya_device_handlers.device import TuyaDevice
from tuya_device_handlers.device_wrapper.service_feeder_schedule import (
    FeederSchedule,
    get_feeder_schedule_wrapper,
)
from tuya_sharing import Manager

from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

FEEDING_ENTRY_SCHEMA = probatio.Schema(
    {
        probatio.Optional("days"): [probatio.In(DAYS)],
        probatio.Required("time"): str,
        probatio.Required("portion"): int,
        probatio.Required("enabled"): bool,
    }
)


class TuyaService(StrEnum):
    """Store keys for Tuya services."""

    GET_FEEDER_MEAL_PLAN = "get_feeder_meal_plan"
    SET_FEEDER_MEAL_PLAN = "set_feeder_meal_plan"


class TuyaServiceArgument(StrEnum):
    """Store keys for Tuya service arguments."""

    MEAL_PLAN = "meal_plan"


def _get_tuya_device(hass: HomeAssistant, device_id: str) -> tuple[TuyaDevice, Manager]:
    """Get a Tuya device and manager from a Home Assistant device registry ID."""
    device_registry = dr.async_get(hass)
    device_entry = device_registry.async_get(device_id)
    if device_entry is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={
                "device_id": device_id,
            },
        )

    # Find the Tuya device ID from identifiers
    tuya_device_id = None
    for identifier_domain, identifier_value in device_entry.identifiers:
        if identifier_domain == DOMAIN:
            tuya_device_id = identifier_value
            break

    if tuya_device_id is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_tuya_device",
            translation_placeholders={
                "device_id": device_id,
            },
        )

    # Find the device in Tuya config entry
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        listener = entry.runtime_data
        if tuya_device_id in listener.devices:
            return listener.devices[tuya_device_id], listener.manager

    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="device_not_found",
        translation_placeholders={
            "device_id": device_id,
        },
    )


async def async_get_feeder_meal_plan(
    call: ServiceCall,
) -> dict[str, Any]:
    """Handle get_feeder_meal_plan service call."""
    device, _ = _get_tuya_device(call.hass, call.data[CommonServiceArgument.DEVICE_ID])

    if not (wrapper := get_feeder_schedule_wrapper(device)):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_support_meal_plan_status",
            translation_placeholders={
                "device_id": device.id,
            },
        )

    meal_plan = wrapper.read_device_status(device)
    if meal_plan is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="invalid_meal_plan_data",
        )

    return {"meal_plan": meal_plan}


async def async_set_feeder_meal_plan(call: ServiceCall) -> None:
    """Handle set_feeder_meal_plan service call."""
    device, manager = _get_tuya_device(
        call.hass, call.data[CommonServiceArgument.DEVICE_ID]
    )

    if not (wrapper := get_feeder_schedule_wrapper(device)):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_support_meal_plan_function",
            translation_placeholders={
                "device_id": device.id,
            },
        )

    meal_plan: list[FeederSchedule] = call.data[TuyaServiceArgument.MEAL_PLAN]

    await call.hass.async_add_executor_job(
        manager.send_commands,
        device.id,
        wrapper.get_update_commands(device, meal_plan),
    )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up Tuya services."""

    hass.services.async_register(
        DOMAIN,
        TuyaService.GET_FEEDER_MEAL_PLAN,
        async_get_feeder_meal_plan,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): str,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )

    hass.services.async_register(
        DOMAIN,
        TuyaService.SET_FEEDER_MEAL_PLAN,
        async_set_feeder_meal_plan,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): str,
                probatio.Required(TuyaServiceArgument.MEAL_PLAN): probatio.All(
                    list,
                    [FEEDING_ENTRY_SCHEMA],
                ),
            }
        ),
    )
