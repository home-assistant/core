"""Tests of the EnOcean integration."""

from collections.abc import Awaitable, Callable
from typing import Final

from enocean_async import EURID
from enocean_async.gateway import VersionInfo
from enocean_async.protocol.erp1.telegram import ERP1Telegram
from enocean_async.protocol.version import VersionIdentifier

type TelegramReceiver = Callable[[ERP1Telegram], Awaitable[None]]

GATEWAY_EURID: Final = EURID("05:00:00:01")
GATEWAY_VERSION_INFO: Final = VersionInfo(
    app_version=VersionIdentifier(2, 11, 1, 0),
    api_version=VersionIdentifier(2, 6, 3, 0),
    eurid=GATEWAY_EURID,
    device_version=0,
    app_description="GATEWAYCTRL",
)
