"""Services for the Huawei LTE integration."""

from collections.abc import Callable
from enum import StrEnum
from functools import partial
import logging
from typing import TYPE_CHECKING, Any

from huawei_lte_api.enums.sms import StatusEnum
from huawei_lte_api.exceptions import (
    ResponseErrorException,
    ResponseErrorLoginRequiredException,
)
import probatio
from requests.exceptions import RequestException

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, CommonServiceArgument
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import (
    async_get_config_entry,
    async_register_admin_service,
)

from .const import CONF_UNAUTHENTICATED_MODE, DOMAIN
from .utils import merge_sms_parts

if TYPE_CHECKING:
    from . import HuaweiLteConfigEntry, Router

_LOGGER = logging.getLogger(__name__)


class HuaweiLteService(StrEnum):
    """Store keys for Huawei LTE services."""

    DELETE_SMS = "delete_sms"
    GET_SMS_LIST = "get_sms_list"
    MARK_SMS_READ = "mark_sms_read"
    RESUME_INTEGRATION = "resume_integration"
    SUSPEND_INTEGRATION = "suspend_integration"


class HuaweiLteServiceArgument(StrEnum):
    """Store keys for Huawei LTE service arguments."""

    COUNT = "count"
    PAGE = "page"
    SMS_ID = "sms_id"
    URL = "url"


def _whole_number(value: Any) -> int:
    """Validate a whole number, which Coerce(int) would truncate a fraction to."""
    if isinstance(value, bool):
        raise probatio.Invalid("expected a whole number")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    raise probatio.Invalid("expected a whole number")


SERVICE_SCHEMA = probatio.Schema(
    {probatio.Optional(HuaweiLteServiceArgument.URL): cv.url}
)

GET_SMS_LIST_SCHEMA = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.CONFIG_ENTRY_ID): str,
        probatio.Optional(HuaweiLteServiceArgument.PAGE, default=1): probatio.All(
            _whole_number, probatio.Range(min=1)
        ),
        probatio.Optional(HuaweiLteServiceArgument.COUNT, default=20): probatio.All(
            _whole_number, probatio.Range(min=1, max=50)
        ),
    }
)

SMS_ID_SCHEMA = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.CONFIG_ENTRY_ID): str,
        probatio.Required(HuaweiLteServiceArgument.SMS_ID): probatio.All(
            probatio.EnsureList(),
            [probatio.All(_whole_number, probatio.NonNegative())],
        ),
    }
)


def _service_handler(service: ServiceCall) -> None:
    """Apply a service.

    We key this using the router URL instead of its unique id / serial number,
    because the latter is not available anywhere in the UI.
    """
    hass = service.hass
    routers = [
        entry.runtime_data for entry in hass.config_entries.async_loaded_entries(DOMAIN)
    ]
    if url := service.data.get(HuaweiLteServiceArgument.URL):
        router = next((router for router in routers if router.url == url), None)
    elif not routers:
        _LOGGER.error("%s: no routers configured", service.service)
        return
    elif len(routers) == 1:
        router = routers[0]
    else:
        _LOGGER.error(
            "%s: more than one router configured, must specify one of URLs %s",
            service.service,
            sorted(router.url for router in routers),
        )
        return
    if not router:
        _LOGGER.error("%s: router %s unavailable", service.service, url)
        return

    if service.service == HuaweiLteService.RESUME_INTEGRATION:
        # Login will be handled automatically on demand
        router.suspended = False
        _LOGGER.debug("%s: %s", service.service, "done")
    elif service.service == HuaweiLteService.SUSPEND_INTEGRATION:
        # Set first, so that nothing logs back in while logging out
        router.suspended = True
        router.logout()
        _LOGGER.debug("%s: %s", service.service, "done")
    else:
        _LOGGER.error("%s: unsupported service", service.service)


@callback
def _async_get_router(call: ServiceCall) -> Router:
    """Return the router a SMS action is targeting."""
    entry: HuaweiLteConfigEntry = async_get_config_entry(
        call.hass, DOMAIN, call.data[CommonServiceArgument.CONFIG_ENTRY_ID]
    )
    router = entry.runtime_data
    _raise_if_suspended(router)
    return router


def _raise_if_suspended(router: Router) -> None:
    """Refuse to access a suspended router."""
    if router.suspended:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="router_suspended"
        )


def _call_router[_T](router: Router, func: Callable[[], _T]) -> _T:
    """Call the router, logging in again if the session has expired."""
    # The router may get suspended while a job is queued or between messages
    _raise_if_suspended(router)
    try:
        return func()
    except ResponseErrorLoginRequiredException:
        if router.config_entry.options.get(CONF_UNAUTHENTICATED_MODE):
            raise
        _raise_if_suspended(router)
        router.client.user.login(
            router.config_entry.data.get(CONF_USERNAME, ""),
            router.config_entry.data.get(CONF_PASSWORD, ""),
        )
        if router.suspended:
            router.logout()  # Suspended while logging in, do not leave a session
        _raise_if_suspended(router)
        return func()


async def _async_get_sms_list(call: ServiceCall) -> ServiceResponse:
    """List the messages in the router inbox."""
    router = _async_get_router(call)
    get_sms_list = partial(
        router.client.sms.get_sms_list,
        page=call.data[HuaweiLteServiceArgument.PAGE],
        read_count=call.data[HuaweiLteServiceArgument.COUNT],
    )
    try:
        response = await call.hass.async_add_executor_job(
            _call_router, router, get_sms_list
        )
    except (ResponseErrorException, RequestException) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="sms_list_failed"
        ) from err
    return {
        "messages": [
            {
                "sms_id": int(message["Index"]),
                "sms_ids": message["PartIndexes"],
                "phone": message.get("Phone"),
                "content": message.get("Content"),
                "date": message.get("Date"),
                "read": message.get("Smstat") != str(StatusEnum.NEW.value),
            }
            for message in merge_sms_parts(response["Messages"]["Message"])
        ]
    }


def _modify_messages(
    router: Router,
    func: Callable[[int], Any],
    sms_ids: list[int],
    translation_key: str,
) -> None:
    """Apply a router call to each message, stopping at the first failure."""
    for sms_id in sms_ids:
        try:
            _call_router(router, partial(func, sms_id))
        except (ResponseErrorException, RequestException) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=translation_key,
                translation_placeholders={"sms_id": str(sms_id)},
            ) from err


async def _async_mark_sms_read(call: ServiceCall) -> None:
    """Mark messages as read."""
    router = _async_get_router(call)
    await call.hass.async_add_executor_job(
        _modify_messages,
        router,
        router.client.sms.set_read,
        call.data[HuaweiLteServiceArgument.SMS_ID],
        "sms_mark_read_failed",
    )


async def _async_delete_sms(call: ServiceCall) -> None:
    """Delete messages."""
    router = _async_get_router(call)
    await call.hass.async_add_executor_job(
        _modify_messages,
        router,
        router.client.sms.delete_sms,
        call.data[HuaweiLteServiceArgument.SMS_ID],
        "sms_delete_failed",
    )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services for the Huawei LTE integration."""
    for service in (
        HuaweiLteService.RESUME_INTEGRATION,
        HuaweiLteService.SUSPEND_INTEGRATION,
    ):
        async_register_admin_service(
            hass,
            DOMAIN,
            service,
            _service_handler,
            schema=SERVICE_SCHEMA,
        )
    async_register_admin_service(
        hass,
        DOMAIN,
        HuaweiLteService.GET_SMS_LIST,
        _async_get_sms_list,
        schema=GET_SMS_LIST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        HuaweiLteService.MARK_SMS_READ,
        _async_mark_sms_read,
        schema=SMS_ID_SCHEMA,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        HuaweiLteService.DELETE_SMS,
        _async_delete_sms,
        schema=SMS_ID_SCHEMA,
    )
