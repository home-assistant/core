"""Services for the Daikin integration."""

from enum import StrEnum

from aiohttp import ClientError
import probatio
from pydaikin.exceptions import DaikinException

from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_extract_config_entry_ids

from .const import DOMAIN
from .coordinator import DaikinConfigEntry


class DaikinService(StrEnum):
    """Store keys for Daikin services."""

    SET_DEMAND_CONTROL = "set_demand_control"


class DaikinServiceArgument(StrEnum):
    """Store keys for Daikin service arguments."""

    EN_DEMAND = "en_demand"
    MAX_POW = "max_pow"
    MODE = "mode"


MODE_MANUAL = "manual"
MODE_AUTO = "auto"

DAIKIN_DEMAND_CONTROL_MODES: dict[str, int] = {
    MODE_MANUAL: 0,
    MODE_AUTO: 2,
}

SET_DEMAND_CONTROL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
        probatio.Required(DaikinServiceArgument.EN_DEMAND): bool,
        probatio.Optional(DaikinServiceArgument.MAX_POW, default=100): probatio.All(
            probatio.Coerce(int), probatio.Range(min=40, max=100)
        ),
        probatio.Optional(DaikinServiceArgument.MODE, default=MODE_MANUAL): probatio.In(
            DAIKIN_DEMAND_CONTROL_MODES
        ),
    }
)


async def _extract_config_entry(call: ServiceCall) -> DaikinConfigEntry:
    """Extract the Daikin config entry targeted by a service call."""
    target_entry_ids = await async_extract_config_entry_ids(call)
    target_entries: list[DaikinConfigEntry] = [
        loaded_entry
        for loaded_entry in call.hass.config_entries.async_loaded_entries(DOMAIN)
        if loaded_entry.entry_id in target_entry_ids
    ]
    if not target_entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="demand_control_invalid_device",
        )
    return target_entries[0]


async def async_set_demand_control(call: ServiceCall) -> None:
    """Set the demand control maximum power of the unit."""
    entry = await _extract_config_entry(call)
    device = entry.runtime_data.device
    if not device.support_demand_control:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="demand_control_unsupported",
        )
    try:
        await device.set_demand_control(
            en_demand="on" if call.data[DaikinServiceArgument.EN_DEMAND] else "off",
            max_pow=call.data[DaikinServiceArgument.MAX_POW],
            mode=DAIKIN_DEMAND_CONTROL_MODES[call.data[DaikinServiceArgument.MODE]],
        )
    except (DaikinException, ClientError, TimeoutError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="error_communicating",
            translation_placeholders={"error": str(err) or type(err).__name__},
        ) from err
    await entry.runtime_data.async_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the Daikin services."""
    hass.services.async_register(
        DOMAIN,
        DaikinService.SET_DEMAND_CONTROL,
        async_set_demand_control,
        SET_DEMAND_CONTROL_SCHEMA,
    )
