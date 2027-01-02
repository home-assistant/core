"""Constants for the Islamic Prayer component."""

from typing import Final

DOMAIN: Final = "islamic_prayer_times"
NAME: Final = "Islamic Prayer Times"

CONF_CALC_METHOD: Final = "calculation_method"

CALC_METHODS: Final = [
    "jafari",
    "karachi",
    "isna",
    "mwl",
    "makkah",
    "egypt",
    "tehran",
    "gulf",
    "kuwait",
    "qatar",
    "singapore",
    "france",
    "turkey",
    "russia",
    "moonsighting",
    "dubai",
    "jakim",
    "tunisia",
    "algeria",
    "kemenag",
    "morocco",
    "portugal",
    "jordan",
    "custom",
]
DEFAULT_CALC_METHOD: Final = "isna"

CONF_LAT_ADJ_METHOD: Final = "latitude_adjustment_method"
LAT_ADJ_METHODS: Final = ["middle_of_the_night", "one_seventh", "angle_based"]
DEFAULT_LAT_ADJ_METHOD: Final = "middle_of_the_night"

CONF_MIDNIGHT_MODE: Final = "midnight_mode"
MIDNIGHT_MODES: Final = ["standard", "jafari"]
DEFAULT_MIDNIGHT_MODE: Final = "standard"

CONF_ISHA_CALENDAR_END: Final = "isha_calendar_end"
ISHA_CALENDAR_ENDS: Final = {
    "first_third": "Firstthird",
    "half_night": "Midnight",
    "next_fajr": "Fajr",
}
DEFAULT_ISHA_CALENDAR_END: Final = "half_night"

CONF_SCHOOL: Final = "school"
SCHOOLS: Final = ["shafi", "hanafi"]
DEFAULT_SCHOOL: Final = "shafi"

CONF_FAJR_ANGLE: Final = "fajr_angle"
CONF_MAGHRIB_ANGLE: Final = "maghrib_angle"
CONF_ISHA_ANGLE: Final = "isha_angle"
DEFAULT_FAJR_ANGLE: Final = 18.0
DEFAULT_ISHA_ANGLE: Final = 17.0

CONF_OFFSETS: Final = "offsets"
CONF_FAJR_OFFSET: Final = "fajr_offset"
CONF_SUNRISE_OFFSET: Final = "sunrise_offset"
CONF_DHUHR_OFFSET: Final = "dhuhr_offset"
CONF_ASR_OFFSET: Final = "asr_offset"
CONF_MAGHRIB_OFFSET: Final = "maghrib_offset"
CONF_ISHA_OFFSET: Final = "isha_offset"
CONF_MIDNIGHT_OFFSET: Final = "midnight_offset"
