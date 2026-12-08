"""Constants for Hunter Douglas Powerview hub."""

from aiohttp.client_exceptions import ServerDisconnectedError
from aiopvapi.helpers.aiorequest import (
    PvApiConnectionError,
    PvApiEmptyData,
    PvApiMaintenance,
    PvApiResponseStatusError,
)

DOMAIN = "hunterdouglas_powerview"
MANUFACTURER = "Hunter Douglas"

STATE_ATTRIBUTE_ROOM_NAME = "room_name"
STATE_ATTRIBUTE_EXECUTION_TIME = "execution_time"
STATE_ATTRIBUTE_EXECUTION_DAYS = "execution_days"

HUB_EXCEPTIONS = (
    ServerDisconnectedError,
    TimeoutError,
    PvApiConnectionError,
    PvApiResponseStatusError,
    PvApiMaintenance,
    PvApiEmptyData,
)
