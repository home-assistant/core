"""Constants for the evohome tests."""

from typing import Any, Final

ACCESS_TOKEN: Final = "at_1dc7z657UKzbhKA..."
REFRESH_TOKEN: Final = "rf_jg68ZCKYdxEI3fF..."
SESSION_ID: Final = "F7181186..."
USERNAME: Final = "test_user@gmail.com"
USER_ID: Final = "2263181"  # of the default install
TOKEN_STORE_KEY: Final = f"evohome.{USER_ID}"

# The h-numbers refer to issues in HA's core repo
TEST_INSTALLS: Final = (
    "minimal",  # evohome: single zone, no DHW
    "default",  # evohome: multi-zone, with DHW
    "h032585",  # VisionProWifi: no preset modes for TCS, zoneId=systemId
    "h099625",  # RoundThermostat
    "h139906",  # zone with null schedule
    "h157546",  # tcs with long 8-digit system_id
    "sys_004",  # RoundModulation; multi-location account, empty gateway
    "sys_006",  # multi-location account, lots of faults
)
#   "botched",  # as default: but with activeFaults, ghost & unsupported zones

TEST_INSTALLS_WITH_DHW: Final = ("default", "botched", "sys_006")

# a valid token cache for USERNAME, as saved by the integration
CACHED_TOKENS: Final[dict[str, Any]] = {
    "version": 1,
    "minor_version": 1,
    "key": TOKEN_STORE_KEY,
    "data": {
        "username": USERNAME,
        "refresh_token": "refresh_token",
        "access_token": "access_token",
        "access_token_expires": "2099-01-01T00:00:00+00:00",
        "session_id": "session_id",
        "session_id_expires": "2099-01-01T00:00:00+00:00",
    },
}
