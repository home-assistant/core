"""Constants for the ENGIE Belgium integration."""

from datetime import timedelta
from enum import StrEnum
import logging
from zoneinfo import ZoneInfo

from aioengiebelgium import TouDirectionSchedule, TouGridMeterSchedule, TouSchedule

DOMAIN = "engie_be"
ATTRIBUTION = "Data provided by ENGIE Belgium"

LOGGER = logging.getLogger(__package__)

CONF_MFA_METHOD = "mfa_method"
CONF_REFRESH_TOKEN = "refresh_token"

USER_MANAGEMENT_URL = (
    "https://www.engie.be/nl/energiedesk/usermanagement/manage-access/"
)

BRUSSELS_TIME_ZONE = ZoneInfo("Europe/Brussels")

CONTRACTS_RETRY_INTERVAL = timedelta(minutes=5)

RELATIONS_SCAN_INTERVAL = timedelta(hours=1)
PRICES_SCAN_INTERVAL = timedelta(hours=1)
EPEX_SCAN_INTERVAL = timedelta(hours=1)
PEAKS_SCAN_INTERVAL = timedelta(hours=1)
TOU_SCAN_INTERVAL = timedelta(hours=1)
HAPPY_HOURS_SCAN_INTERVAL = timedelta(hours=1)
SOLAR_SURPLUS_SCAN_INTERVAL = timedelta(hours=1)


class EngieBeTouDirection(StrEnum):
    """Direction of a time-of-use schedule."""

    OFFTAKE = "offtake"
    INJECTION = "injection"

    def schedule(self, schedule: TouSchedule) -> TouDirectionSchedule | None:
        """Return the part of a time-of-use schedule for this direction."""
        return (
            schedule.offtake
            if self is EngieBeTouDirection.OFFTAKE
            else schedule.injection
        )


class EngieBeTouSource(StrEnum):
    """Source of a time-of-use schedule."""

    SUPPLIER = "supplier"
    NETWORK = "network"

    def schedule(self, meter: TouGridMeterSchedule) -> TouSchedule | None:
        """Return the time-of-use schedule of this source on a grid meter."""
        return meter.supplier if self is EngieBeTouSource.SUPPLIER else meter.dgo_tgo
