"""Support for KEBA charging station services."""

import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN, KebaService, KebaServiceArgument


def _whole_number(value: float) -> int:
    """Convert a float to an int, rejecting fractions instead of truncating them."""
    if not value.is_integer():
        raise probatio.Invalid("expected a whole number")
    return int(value)


# The ranges are the ones keba-kecontact checks before sending a command.
SET_ENERGY_SCHEMA = probatio.Schema(
    {
        probatio.Required(KebaServiceArgument.ENERGY): probatio.All(
            probatio.Coerce(float),
            probatio.Any(0, probatio.Range(min=1, max=10000, max_included=False)),
        )
    }
)
SET_CURRENT_SCHEMA = probatio.Schema(
    {
        probatio.Required(KebaServiceArgument.CURRENT): probatio.All(
            probatio.Coerce(float),
            probatio.Any(0, probatio.Range(min=6, max=63, max_included=False)),
        )
    }
)
SET_FAILSAFE_SCHEMA = probatio.Schema(
    {
        probatio.Required(KebaServiceArgument.FAILSAFE_TIMEOUT): probatio.All(
            probatio.Coerce(float),
            _whole_number,
            probatio.Any(0, probatio.Range(min=10, max=600)),
        ),
        probatio.Required(KebaServiceArgument.FAILSAFE_FALLBACK): probatio.All(
            probatio.Coerce(float), probatio.Any(0, probatio.Range(min=6, max=63))
        ),
        probatio.Required(KebaServiceArgument.FAILSAFE_PERSIST): probatio.All(
            probatio.Coerce(float), _whole_number, probatio.In([0, 1])
        ),
    }
)

_SERVICE_MAP: dict[str, tuple[str, probatio.Schema | None]] = {
    KebaService.REQUEST_DATA: ("async_request_data", None),
    KebaService.SET_ENERGY: ("async_set_energy", SET_ENERGY_SCHEMA),
    KebaService.SET_CURRENT: ("async_set_current", SET_CURRENT_SCHEMA),
    KebaService.AUTHORIZE: ("async_start", None),
    KebaService.DEAUTHORIZE: ("async_stop", None),
    KebaService.ENABLE: ("async_enable_ev", None),
    KebaService.DISABLE: ("async_disable_ev", None),
    KebaService.SET_FAILSAFE: ("async_set_failsafe", SET_FAILSAFE_SCHEMA),
}


async def _async_execute_service(call: ServiceCall) -> None:
    """Execute a service to KEBA charging station."""
    entries = call.hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )
    keba = entries[0].runtime_data
    function_call = getattr(keba, _SERVICE_MAP[call.service][0])
    await function_call(call.data)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the KEBA services."""
    for service, (_, schema) in _SERVICE_MAP.items():
        hass.services.async_register(
            DOMAIN, service, _async_execute_service, schema=schema
        )
