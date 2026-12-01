"""Helpers for the Fully Kiosk Browser integration."""

from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any

from aiohttp import ClientError
from fullykiosk import FullyKioskError

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN


def fully_kiosk_exception_handler[**_P, _R](
    func: Callable[_P, Coroutine[Any, Any, _R]],
) -> Callable[_P, Coroutine[Any, Any, _R]]:
    """Raise translated errors for failed Fully Kiosk Browser requests."""

    @wraps(func)
    async def handler(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return await func(*args, **kwargs)
        except FullyKioskError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_error",
            ) from err
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err

    return handler
